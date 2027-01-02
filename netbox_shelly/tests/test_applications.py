import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless
from importlib.util import find_spec

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.models import ProtectedError
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from core.choices import DataSourceStatusChoices
from core.models import DataFile, DataSource
from dcim.models import Device

from netbox_shelly.application_engine import DeploymentError, apply, prepare
from netbox_shelly.application_jobs import reconcile_applications
from netbox_shelly.application_models import (
    Application, ApplicationOrigin, ApplicationPromotion, ChannelApplication, Deployment, Membership, Operation,
)
from netbox_shelly.application_sources import import_applications, refresh_source, source_catalogue
from netbox_shelly.catalogue import git
from netbox_shelly.distribution import promote_revision, review_promotion
from netbox_shelly.manifest import MANIFEST, ManifestError, parse_manifest
from netbox_shelly.models import Channel
from netbox_shelly.rpc import ShellyCliError

from .test_plugin import inventory, publish


def definition():
    return {"schema_version": 1, "applications": [
        {"id": "energy", "title": "Energy", "version": "2.4.0-dev", "doc": "README.md",
         "components": [
             {"id": "report", "fname": "report.js", "depends_on": ["collect"]},
             {"id": "collect", "fname": "collect.js", "start_on_boot": True},
             {"id": "monitor", "fname": "monitor.js", "depends_on": ["report"]},
         ]},
        {"id": "watchdog", "title": "Watchdog", "version": "1.0", "components": [
            {"id": "watchdog", "fname": "watchdog.js"},
        ]},
    ]}


def file(source, path, text):
    content = text.encode("utf-8")
    return DataFile.objects.update_or_create(source=source, path=path, defaults={
        "hash": hashlib.sha256(content).hexdigest(), "size": len(content), "data": content,
        "last_updated": timezone.now(),
    })[0]


def sync_stamp(source):
    source.last_synced = timezone.now()
    source.status = DataSourceStatusChoices.COMPLETED
    source.save(update_fields=("last_synced", "status"))


class ApplicationTest(TestCase):
    def setUp(self):
        self.source = DataSource.objects.create(name="Git example", type="git", source_url="/unused", parameters={})
        self.manifest = definition()
        file(self.source, MANIFEST, json.dumps(self.manifest))
        for name in ("collect.js", "report.js", "monitor.js", "watchdog.js", "README.md"):
            file(self.source, name, f"print({name!r});")
        sync_stamp(self.source)
        self.operator = get_user_model().objects.create_superuser("operator")
        self.reviewer = get_user_model().objects.create_superuser("reviewer")
        self.client.force_login(self.operator)
        self.config = {"simulate": True, "lab_file": "", "secret_directory": ""}

    def test_schema_errors_and_missing_files(self):
        catalog = source_catalogue(self.source)
        self.assertEqual(list(catalog), ["energy", "watchdog"])
        self.assertEqual([x["id"] for x in catalog["energy"][1]["components"]], ["collect", "report", "monitor"])
        for mutation in ("version", "app_duplicate", "component_duplicate", "cycle", "path", "secret"):
            manifest = definition()
            app = manifest["applications"][0]
            if mutation == "version":
                manifest["schema_version"] = 2
            elif mutation == "app_duplicate":
                manifest["applications"].append(app)
            elif mutation == "component_duplicate":
                app["components"].append(app["components"][0])
            elif mutation == "cycle":
                app["components"][1]["depends_on"] = ["report"]
            elif mutation == "path":
                app["components"][0]["fname"] = "../outside.js"
            else:
                app["parameters"] = {"password": {"type": "string", "secret": True, "default": "never"}}
            with self.subTest(mutation=mutation), self.assertRaises(ManifestError):
                parse_manifest(json.dumps(manifest))
        self.source.datafiles.filter(path="report.js").delete()
        with self.assertRaises(ManifestError):
            source_catalogue(self.source)
        self.source.datafiles.filter(path=MANIFEST).delete()
        with self.assertRaises(ManifestError):
            source_catalogue(self.source)

    def test_revision_history_immutable_and_idempotent(self):
        import_applications(self.source.pk, ["energy", "watchdog"])
        app = Application.objects.get(identifier="energy")
        first = app.revisions.get()
        self.assertEqual(first.number, 1)
        file(self.source, "README.md", "Edited documentation")
        file(self.source, "watchdog.js", "print(2);")
        sync_stamp(self.source)
        refresh_source(self.source.pk)
        self.assertEqual(app.revisions.count(), 1)
        self.assertEqual(Application.objects.get(identifier="watchdog").revisions.count(), 2)

        file(self.source, "collect.js", "print(3);")
        sync_stamp(self.source)
        refresh_source(self.source.pk)
        second = app.revisions.first()
        self.assertEqual((second.number, second.version), (2, first.version))
        self.assertNotEqual(second.digest, first.digest)
        self.manifest["applications"][0]["version"] = "2.4.0"
        file(self.source, MANIFEST, json.dumps(self.manifest))
        sync_stamp(self.source)
        refresh_source(self.source.pk)
        self.assertEqual(app.revisions.first().number, 3)

        file(self.source, "collect.js", first.definition["components"][0]["code"])
        self.manifest["applications"][0]["version"] = first.version
        file(self.source, MANIFEST, json.dumps(self.manifest))
        sync_stamp(self.source)
        refresh_source(self.source.pk)
        origin = app.origins.get()
        self.assertEqual(origin.observations.first().revision, first)
        self.assertEqual(app.revisions.count(), 3)
        first.version = "changed"
        with self.assertRaises(ValidationError):
            first.save()
        self.assertEqual(first.definition["components"][0]["code"], "print('collect.js');")
        with self.assertRaises(ProtectedError):
            first.delete()

    def test_invalid_or_failed_source_preserves_last_revision(self):
        import_applications(self.source.pk, ["energy"])
        origin = ApplicationOrigin.objects.get()
        self.source.status = DataSourceStatusChoices.FAILED
        self.source.save(update_fields=("status",))
        file(self.source, "report.js", "print(42);")
        refresh_source(self.source.pk)
        self.assertEqual(origin.observations.count(), 1)
        file(self.source, MANIFEST, "{broken")
        sync_stamp(self.source)
        refresh_source(self.source.pk)
        origin.refresh_from_db()
        self.assertTrue(origin.error)
        self.source.datafiles.filter(path=MANIFEST).delete()
        sync_stamp(self.source)
        refresh_source(self.source.pk)
        self.assertEqual(origin.application.revisions.count(), 1)

    def test_import_identity_is_explicit(self):
        import_applications(self.source.pk, ["energy"])
        app = Application.objects.get()
        source2 = DataSource.objects.create(name="Other source", type="git", source_url="/different")
        for entry in self.source.datafiles.all():
            file(source2, entry.path, entry.data_as_string)
        sync_stamp(source2)
        import_applications(source2.pk, ["energy"], existing=app)
        self.assertEqual(app.origins.count(), 2)
        self.assertEqual(app.revisions.count(), 1)
        import_applications(source2.pk, ["watchdog"])
        self.assertEqual(Application.objects.count(), 2)

    def test_native_data_source_detail_opens_before_and_after_import(self):
        route = self.source.get_absolute_url()
        self.assertContains(self.client.get(route), self.source.name)
        import_applications(self.source.pk, ["energy"])
        self.assertContains(self.client.get(route), self.source.name)

    def test_catalogue_source_selector_includes_only_candidates_and_imported_sources(self):
        import_applications(self.source.pk, ["energy"])
        self.source.datafiles.filter(path=MANIFEST).delete()
        candidate = DataSource.objects.create(name="Candidate", type="git", source_url="/candidate")
        file(candidate, MANIFEST, "{}")
        for index in range(10):
            file(candidate, f"file-{index}.js", "")
        unrelated = DataSource.objects.create(name="Unrelated", type="git", source_url="/unrelated")
        file(unrelated, "README.md", "")

        response = self.client.get(reverse("plugins:netbox_shelly:application_catalogue"))
        self.assertEqual(response.status_code, 200)
        self.assertCountEqual(response.context["sources"], [candidate, self.source])

    def test_full_simulated_acceptance_with_conflict_and_recovery(self):
        import_applications(self.source.pk, ["energy"])
        app = Application.objects.get()
        one = app.revisions.get()
        device_type, role, site, _ = inventory()
        device = Device.objects.create(name="test-shelly", device_type=device_type, role=role, site=site)
        new_device = Device.objects.create(name="test-new", device_type=device_type, role=role, site=site)
        channel = Channel.objects.create(name="Development", auto_install=True, auto_update=True, confirmation=False)
        fixed = Channel.objects.create(name="Production", approval=True)
        staging = Channel.objects.create(name="Testing")
        testing = ChannelApplication.objects.create(channel=staging, application=app, revision=one)
        target = ChannelApplication.objects.create(
            channel=channel, application=app, policy=ChannelApplication.Policy.FOLLOW, origin=app.origins.get(),
        )
        locked = ChannelApplication.objects.create(channel=fixed, application=app, policy=ChannelApplication.Policy.FIXED)
        Membership.objects.create(device=device, channel=channel)
        reconcile_applications(self.config)
        installation = Deployment.objects.get()
        self.assertEqual(installation.device, device)
        self.assertFalse(Deployment.objects.filter(device=new_device).exists())
        self.assertEqual(installation.operations.get().state, Operation.State.SIMULATED)
        self.assertIsNone(installation.installed_id)

        initial = promote_revision(locked, one, "operator", "Approved baseline", requester=self.operator.pk)
        review_promotion(initial, self.reviewer, True)
        file(self.source, "report.js", "print(2);")
        sync_stamp(self.source)
        reconcile_applications(self.config)
        reconcile_applications(self.config)
        two = app.revisions.first()
        target.refresh_from_db()
        locked.refresh_from_db()
        self.assertEqual(target.revision, two)
        self.assertEqual(locked.revision, one)
        testing.refresh_from_db()
        self.assertEqual(testing.revision, one)
        self.assertEqual(installation.operations.count(), 2)
        membership = Membership.objects.create(device=device, channel=fixed)
        reconcile_applications(self.config)
        installation.refresh_from_db()
        self.assertEqual(installation.state, Deployment.State.CONFLICT)

        promote_revision(testing, two, "operator", "Ready for staging", source_channel=channel)
        request = promote_revision(locked, two, "operator", "Tested in staging",
                                   source_channel=staging, requester=self.operator.pk)
        with self.assertRaises(ValidationError):
            review_promotion(request, self.operator, True)
        review_promotion(request, self.reviewer, True)
        self.source.delete()
        reconcile_applications(self.config)
        installation.refresh_from_db()
        self.assertEqual(installation.desired, two)
        self.assertEqual(installation.operations.count(), 2)
        Operation.objects.create(deployment=installation, revision=one, action="rollback", actor="operator")
        reconcile_applications(self.config)
        self.assertEqual(installation.operations.first().state, Operation.State.SIMULATED)
        membership.delete()
        Membership.objects.filter(device=device).delete()
        reconcile_applications(self.config)
        installation.refresh_from_db()
        self.assertEqual(installation.state, Deployment.State.ORPHAN)
        self.assertEqual(installation.operations.count(), 3)

    def test_interface_import_selection_and_i18n(self):
        route = reverse("plugins:netbox_shelly:application_catalogue")
        self.assertContains(self.client.get(route, {"source": self.source.pk}), "report.js")
        response = self.client.post(route, {"source": self.source.pk, "applications": ["energy"]})
        self.assertEqual(response.status_code, 302)
        application = Application.objects.get()
        self.assertContains(self.client.get(reverse("plugins:netbox_shelly:application", args=[application.pk])), "collect.js")
        channel = Channel.objects.create(name="Test")
        device_type, role, site, _ = inventory()
        good = Device.objects.create(name="shelly-bulk", device_type=device_type, role=role, site=site)
        membership = reverse("plugins:netbox_shelly:app_memberships", args=[channel.pk])
        response = self.client.post(f"{membership}?q=shelly-bulk", {"all_devices": "yes"})
        self.assertContains(response, good.name)
        self.assertFalse(Membership.objects.exists())
        response = self.client.post(f"{membership}?q=shelly-bulk", {
            "all_devices": "yes", "confirm": response.context["token"],
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Membership.objects.get().device, good)
        channel_list = reverse("plugins:netbox_shelly:app_channels")
        self.client.cookies["django_language"] = "en"
        self.assertContains(self.client.get(channel_list), "Distribution Channels")
        self.client.cookies["django_language"] = "pt-pt"
        with override("pt-pt"):
            from django.utils.translation import gettext
            self.assertEqual(gettext("Distribution Channels"), "Canais de distribuição")

    def test_batch_preview_and_read_only_api(self):
        import_applications(self.source.pk, ["energy", "watchdog"])
        channel = Channel.objects.create(name="Stage", approval=True)
        revisions = []
        for app in Application.objects.all():
            ChannelApplication.objects.create(channel=channel, application=app)
            revisions.append(app.revisions.get().pk)
        route = reverse("plugins:netbox_shelly:app_promote")
        data = {"target": channel.pk, "revisions": revisions, "reason": "Batch test"}
        preview = self.client.post(route, data)
        self.assertContains(preview, "Review changes")
        self.assertFalse(ApplicationPromotion.objects.exists())
        self.assertEqual(self.client.post(route, {**data, "confirm": preview.context["token"]}).status_code, 302)
        self.assertEqual(ApplicationPromotion.objects.filter(state=ApplicationPromotion.State.PENDING).count(), 2)
        route = "/api/plugins/shelly/applications/"
        self.assertEqual(self.client.get(route).status_code, 200)
        self.assertEqual(self.client.post(route, {}).status_code, 405)
        self.client.force_login(get_user_model().objects.create_user("readonly-unprivileged"))
        self.assertEqual(self.client.get(route).status_code, 403)

    def test_membership_survives_inventory_changes(self):
        from dcim.models import Site

        device_type, role, site, _script = inventory()
        channel = Channel.objects.create(name="Lab")
        first = Device.objects.create(name="first", device_type=device_type, role=role, site=site)
        Membership.objects.create(channel=channel, device=first)
        first.tags.add("in-service")
        first.site = Site.objects.create(name="Other", slug="other")
        first.save()
        second = Device.objects.create(name="second", device_type=device_type, role=role, site=first.site)
        second.tags.add("in-service")
        self.assertEqual(list(Membership.objects.values_list("device_id", flat=True)), [first.pk])

    @skipUnless(find_spec("dulwich"), "Install the native NetBox Git dependency")
    def test_native_git_default_branch_named_branch_and_tag(self):
        with TemporaryDirectory() as directory:
            repo = Path(directory)
            git(repo, "init", "-b", "trunk")
            (repo / MANIFEST).write_text(json.dumps(self.manifest), encoding="utf-8")
            for name in ("collect.js", "report.js", "monitor.js", "watchdog.js", "README.md"):
                (repo / name).write_text("print(1);", encoding="utf-8")
            git(repo, "add", ".")
            git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "v1")
            git(repo, "tag", "stable")
            git(repo, "branch", "named")
            (repo / "collect.js").write_text("print(2);", encoding="utf-8")
            git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-am", "v2")
            self.source.source_url = directory
            for reference, expected in (("", "print(2);"), ("named", "print(1);"), ("stable", "print(1);")):
                self.source.parameters = {"branch": reference} if reference else {}
                self.source.save()
                self.source.sync()
                self.assertEqual(source_catalogue(self.source)["energy"][1]["components"][0]["code"], expected)
            catalogue = reverse("plugins:netbox_shelly:application_catalogue")
            self.assertContains(self.client.get(self.source.get_absolute_url()), self.source.name)
            self.assertRedirects(
                self.client.post(catalogue, {"source": self.source.pk, "applications": ["energy"]}),
                f"{catalogue}?source={self.source.pk}",
            )
            self.assertTrue(ApplicationOrigin.objects.filter(source=self.source, application__identifier="energy").exists())
            self.assertContains(self.client.get(self.source.get_absolute_url()), self.source.name)


class BusySourceTest(TransactionTestCase):
    def test_import_and_refresh_do_not_wait_for_busy_source(self):
        source = DataSource.objects.create(name="Busy Git source", type="git", source_url="/unused")
        file(source, MANIFEST, json.dumps(definition()))
        for name in ("collect.js", "report.js", "monitor.js", "watchdog.js", "README.md"):
            file(source, name, f"print({name!r});")
        sync_stamp(source)
        import_applications(source.pk, ["energy"])
        origin = ApplicationOrigin.objects.get(source=source)
        file(source, "collect.js", "print(2);")
        sync_stamp(source)

        self.client.force_login(get_user_model().objects.create_superuser("import-operator"))
        catalogue = reverse("plugins:netbox_shelly:application_catalogue")
        with connection.Database.connect(**connection.get_connection_params()) as writer, writer.cursor() as cursor:
            cursor.execute("SELECT id FROM core_datasource WHERE id = %s FOR UPDATE", (source.pk,))
            try:
                # Bound the regression test even if a future change reintroduces a blocking row lock.
                with connection.cursor() as reader:
                    reader.execute("SET lock_timeout = '2s'")
                response = self.client.post(catalogue, {"source": source.pk, "applications": ["watchdog"]}, follow=True)
                self.assertRedirects(response, f"{catalogue}?source={source.pk}")
                self.assertContains(response, "The source is busy or was removed.")
                self.assertFalse(Application.objects.filter(identifier="watchdog").exists())
                refresh_source(source.pk)
                self.assertEqual(origin.application.revisions.count(), 1)
            finally:
                with connection.cursor() as reader:
                    reader.execute("RESET lock_timeout")

        refresh_source(source.pk)
        self.assertEqual(origin.application.revisions.count(), 2)
        self.client.post(catalogue, {"source": source.pk, "applications": ["watchdog"]})
        self.assertTrue(ApplicationOrigin.objects.filter(source=source, application__identifier="watchdog").exists())


class FakeComponents:
    def __init__(self):
        self.slots = {100: {"name": "external", "code": "unchanged", "running": True, "enable": True}}
        self.next_id = 101
        self.starts = []
        self.failure = None
        self.capacity = 10

    def rpc(self, method, params=None):
        params = params or {}
        slot = params.get("id")
        if method == "Shelly.GetDeviceInfo":
            return {"id": "fake", "gen": 2, "model": "demo", "ver": "1.4.0", "max_scripts": self.capacity}
        if method == "Script.List":
            return {"scripts": [{"id": key, "name": item["name"]} for key, item in self.slots.items()]}
        if method == "Script.Create":
            slot = self.next_id
            self.next_id += 1
            self.slots[slot] = {"name": params["name"], "code": "", "running": False, "enable": False}
            return {"id": slot}
        item = self.slots[slot]
        if method == "Script.GetCode":
            return {"data": item["code"], "left": 0}
        if method == "Script.GetConfig":
            return {"enable": item["enable"]}
        if method == "Script.GetStatus":
            return {"running": item["running"]}
        if method == "Script.Stop":
            item["running"] = False
        if method == "Script.Start":
            if self.failure:
                if self.failure == "once":
                    self.failure = None
                raise ShellyCliError("simulated failure")
            self.starts.append(item["name"])
            item["running"] = True
        if method == "Script.SetConfig":
            item["enable"] = params["config"]["enable"]
        if method == "Script.Delete":
            self.slots.pop(slot)
        return {}

    def get(self, method, params):
        item = self.slots[params["id"]]
        item["code"] = (item["code"] if params["append"] else "") + params["code"]
        return {"len": len(item["code"].encode())}


class EngineTest(TestCase):
    def test_coordinated_install_and_verified_recovery(self):
        source = DataSource.objects.create(name="Native source", type="git", source_url="/repo")
        file(source, MANIFEST, json.dumps(definition()))
        for name in ("collect.js", "report.js", "monitor.js", "watchdog.js", "README.md"):
            file(source, name, "print(1);")
        sync_stamp(source)
        import_applications(source.pk, ["energy"])
        app = Application.objects.get()
        first = app.revisions.get()
        device_type, role, site, _ = inventory()
        device = Device.objects.create(name="lab", device_type=device_type, role=role, site=site)
        row = Deployment.objects.create(device=device, application=app)
        client = FakeComponents()

        def run(revision):
            return apply(client, "fake", row, revision, prepare(revision, row, ""), lambda *args: None)

        client.capacity = 3
        with self.assertRaises(DeploymentError):
            run(first)
        self.assertEqual(len(client.slots), 1)
        client.capacity = 10
        result, row.slots, _ = run(first)
        row.installed = first
        self.assertEqual(result, "complete")
        self.assertEqual(client.starts, [record["name"] for record in row.slots.values()])
        self.assertEqual(client.slots[100]["code"], "unchanged")

        file(source, "report.js", "print(2);")
        sync_stamp(source)
        refresh_source(source.pk)
        second = app.revisions.first()
        client.failure = "once"
        result, recovered, _ = run(second)
        self.assertEqual(result, "restored")
        self.assertEqual(recovered, row.slots)
        self.assertEqual(client.slots[row.slots["report"]["slot"]]["code"], "print(1);")
        client.failure = "permanent"
        self.assertEqual(run(second)[0], "failed")


class LegacyConversionTest(TestCase):
    def test_preserves_legacy_parameters_history_and_hold(self):
        from importlib import import_module

        from django.apps import apps
        from django.db import connection
        from netbox_shelly.models import Installation, Status

        items = inventory()
        script = items[-1]
        version = publish(script, "prd", "1.0")
        device_type, role, site, _ = items
        device = Device.objects.create(name="legacy", device_type=device_type, role=role, site=site)
        from netbox_shelly.models import Assignment

        assignment = Assignment.objects.create(
            device=device, script=script, channel_id="prd", policy="pin", pinned_version=version, start_on_boot=True,
            parameters={"interval": 10}, credential_refs={"auth": "legacy-token"},
        )
        Installation.objects.create(
            assignment_id=assignment.pk, device_id=device.pk, device_name=device.name, artifact=version,
            simulated=False, start_on_boot=True, status=Status.SUCCESS, hardware_id="legacy-hardware", remote_slot=2,
        )
        with connection.schema_editor(atomic=False) as editor:
            import_module("netbox_shelly.migrations.0007_legacy_applications").convert(apps, editor)
            import_module("netbox_shelly.migrations.0008_legacy_boot_configuration").boot_configuration(apps, editor)
        row = Deployment.objects.get()
        self.assertTrue(row.hold)
        self.assertEqual(row.parameters, assignment.parameters)
        self.assertEqual(row.credential_refs, assignment.credential_refs)
        self.assertEqual(row.boot_overrides, {script.slug: True})
        self.assertEqual(row.slots[script.slug]["slot"], 2)
        self.assertEqual(row.installed.version, "1.0")
        self.assertEqual(Installation.objects.count(), 1)
        self.assertFalse(Operation.objects.exists())
