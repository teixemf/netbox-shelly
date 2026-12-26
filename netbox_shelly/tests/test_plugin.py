import hashlib
import json
from pathlib import Path
import tempfile
from unittest import skipUnless
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from dcim.models import Device, DeviceRole, DeviceType, Interface, Manufacturer, Site
from ipam.models import IPAddress

from netbox_shelly.catalogue import git, sync
from netbox_shelly.engine import LabTarget
from netbox_shelly.jobs import main_lock, reconcile
from netbox_shelly.models import Assignment, Channel, Installation, Policy, Script, ScriptVersion, Status

from .test_engine import FakeShelly


def inventory():
    manufacturer = Manufacturer.objects.create(name="Shelly Tests", slug="shelly-tests")
    device_type = DeviceType.objects.create(manufacturer=manufacturer, model="Demo", slug="demo")
    role = DeviceRole.objects.create(name="Demo", slug="demo")
    site = Site.objects.create(name="Demo", slug="demo")
    script = Script.objects.create(slug="ha_watchdog")
    return device_type, role, site, script


def publish(script, channel, version, current=True):
    code = f'print("{version}");'
    ScriptVersion.objects.filter(script=script, channel=channel).update(current=False)
    return ScriptVersion.objects.create(
        script=script, channel=channel, version=version, source=code, commit="0" * 40,
        digest=hashlib.sha256(code.encode()).hexdigest(), current=current,
    )


def assignment(inventory_data, name, channel, version=None):
    device_type, role, site, script = inventory_data
    device = Device.objects.create(name=name, device_type=device_type, role=role, site=site)
    return Assignment.objects.create(
        device=device, script=script, channel=channel,
        policy=Policy.PIN if version else Policy.AUTO, pinned_version=version,
    )


def payload_for(version, **extra):
    return {"channel": "prd", "policy": "pin", "pinned_version": version.pk, "enabled": "on", **extra}


class PluginTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.inventory = inventory()
        cls.script = cls.inventory[-1]
        cls.old = publish(cls.script, Channel.PRD, "1.0.0")
        cls.new = publish(cls.script, Channel.PRD, "1.1.0")
        cls.user = get_user_model().objects.create_superuser("operator")
        cls.first = assignment(cls.inventory, "lab-01", Channel.PRD, cls.old)
        cls.second = assignment(cls.inventory, "lab-02", Channel.PRD, cls.old)

    def setUp(self):
        self.client.force_login(self.user)

    def test_direct_and_bulk_prd_edits_require_confirmation(self):
        url = self.first.get_absolute_url()
        response = self.client.post(url, payload_for(self.new))
        self.assertContains(response, "Confirmar alteração de produção")
        self.first.refresh_from_db()
        self.assertEqual(self.first.pinned_version, self.old)
        self.assertRedirects(self.client.post(url, payload_for(self.new, confirm="yes")),
                             reverse("plugins:netbox_shelly:assignment_list"))
        self.first.refresh_from_db()
        self.assertEqual(self.first.pinned_version, self.new)
        url = reverse("plugins:netbox_shelly:bulk_edit")
        data = payload_for(self.old, selected=[self.first.pk, self.second.pk])
        self.assertContains(self.client.post(url, data), "Confirmar alteração de produção")
        self.first.refresh_from_db()
        self.assertEqual(self.first.pinned_version, self.new)
        self.assertEqual(self.client.post(url, {**data, "confirm": "yes"}).status_code, 302)
        self.first.refresh_from_db()
        self.assertEqual(self.first.pinned_version, self.old)

    def test_tab_catalogue_and_history_render(self):
        for url in (
            reverse("dcim:device_shelly", args=[self.first.device_id]),
            reverse("plugins:netbox_shelly:catalogue"),
            reverse("plugins:netbox_shelly:history"),
        ):
            self.assertEqual(self.client.get(url).status_code, 200)

    def test_prd_reconciliation_and_channel_policy(self):
        dev = assignment(self.inventory, "dev-01", Channel.DEV)
        tst = assignment(self.inventory, "tst-01", Channel.TST)
        prd = assignment(self.inventory, "prd-auto", Channel.PRD)
        dev_artifact = publish(self.script, Channel.DEV, "dev-1")
        tst_artifact = publish(self.script, Channel.TST, "tst-1")
        with patch("netbox_shelly.jobs.install") as install:
            reconcile(None)
            reconcile(None)
            self.assertEqual(Installation.objects.count(), 5)
            self.assertEqual(Installation.objects.get(assignment_id=dev.pk).artifact, dev_artifact)
            self.assertEqual(Installation.objects.get(assignment_id=tst.pk).artifact, tst_artifact)
            self.assertEqual(Installation.objects.get(assignment_id=prd.pk).artifact, self.new)
            self.assertEqual(Installation.objects.get(assignment_id=self.first.pk).artifact, self.old)
            released = publish(self.script, Channel.PRD, "1.2.0")
            reconcile(None)
            self.assertEqual(Installation.objects.count(), 6)
            self.assertEqual(Installation.objects.first().artifact, released)
            install.assert_not_called()

    def test_prd_never_uses_rpc_even_for_a_lab_target(self):
        with patch("netbox_shelly.jobs.install") as install:
            reconcile(object())
        self.assertEqual(Installation.objects.filter(status=Status.SIMULATED).count(), 2)
        install.assert_not_called()

    def test_failed_lab_upgrade_suspends_further_writes(self):
        row = assignment(self.inventory, "lab-real", Channel.DEV)
        interface = Interface.objects.create(device=row.device, name="eth0", type="1000base-t")
        address = IPAddress.objects.create(address="192.0.2.10/24", assigned_object=interface)
        row.device.primary_ip4 = address
        row.device.save()
        old = publish(self.script, Channel.DEV, "dev-1")
        lab = LabTarget("shelly-test", "192.0.2.10", frozenset([self.script.slug]))
        client = FakeShelly(slot_name=f"nbs-{self.script.slug}")
        with patch.object(LabTarget, "client", return_value=client):
            reconcile(lab)
            installed = Installation.objects.get(assignment_id=row.pk)
            self.assertEqual(installed.status, Status.SUCCESS)
            self.assertEqual(client.code, old.source)
            publish(self.script, Channel.DEV, "dev-2")
            client.fail_start = True
            reconcile(lab)
            self.assertEqual(Installation.objects.filter(assignment_id=row.pk).first().status, Status.RESTORED)
            publish(self.script, Channel.DEV, "dev-3")
            reconcile(lab)
            self.assertEqual(Installation.objects.filter(assignment_id=row.pk).count(), 2)
            self.assertEqual(client.code, old.source)

    def test_git_ignores_docs_and_rejects_replaced_release(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = Path(temp_dir, "source")
            repo.mkdir()
            cache = Path(temp_dir, "cache")
            git(repo, "init", "-b", "prd")
            git(repo, "config", "user.name", "Test")
            git(repo, "config", "user.email", "test@example.invalid")
            (repo / "shelly.json").write_text(json.dumps({"scripts": [
                {"name": "diagnostico", "path": "script.js", "version": "1.0.0"},
            ]}))
            (repo / "script.js").write_text('print("original");')
            git(repo, "add", ".")
            git(repo, "commit", "-m", "Original")
            git(repo, "branch", "dev")
            git(repo, "branch", "tst")
            self.assertEqual(sync(str(repo), cache), [])
            (repo / "README.md").write_text("Documentação")
            git(repo, "add", ".")
            git(repo, "commit", "-m", "Documentation")
            self.assertEqual(sync(str(repo), cache), [])
            self.assertEqual(ScriptVersion.objects.filter(script__slug="diagnostico").count(), 3)
            (repo / "script.js").write_text('print("changed");')
            git(repo, "commit", "-am", "Attempt to replace release")
            self.assertIn("mudou de conteúdo", sync(str(repo), cache)[0])
            self.assertEqual(ScriptVersion.objects.get(script__slug="diagnostico", channel=Channel.PRD).source,
                             'print("original");')


@skipUnless("netbox_branching" in settings.PLUGINS, "Branching não instalado")
class BranchIntegrationTest(TransactionTestCase):
    databases = "__all__"

    def test_three_updates_are_applied_only_after_merge(self):
        from netbox_branching.models import Branch
        from netbox_branching.utilities import activate_branch

        operator = get_user_model().objects.create_superuser("branch-operator")
        items = inventory()
        old = publish(items[-1], Channel.PRD, "1.0.0")
        new = publish(items[-1], Channel.PRD, "1.1.0")
        rows = [assignment(items, f"device-{n}", Channel.PRD, old) for n in range(5)]
        with main_lock() as acquired:
            self.assertTrue(acquired)
            reconcile(None)
        self.assertEqual(Installation.objects.count(), 5)

        branch = Branch(name="Actualização de teste")
        branch.save(provision=False)
        branch.provision(user=operator)
        self.addCleanup(branch.deprovision)
        branch.refresh_from_db()
        self.assertTrue(branch.ready)
        self.client.force_login(operator)
        url = reverse("plugins:netbox_shelly:bulk_edit")
        response = self.client.post(f"{url}?_branch={branch.schema_id}", payload_for(
            new, selected=[row.pk for row in rows[:3]],
        ))
        self.assertEqual(response.status_code, 302, response.content[:2000])
        with activate_branch(branch):
            self.assertEqual(Assignment.objects.filter(pinned_version=new).count(), 3)
            self.assertEqual(Installation.objects.count(), 5)
            with self.assertRaises(RuntimeError), main_lock():
                pass
        self.assertEqual(Assignment.objects.filter(pinned_version=new).count(), 0)
        reconcile(None)
        self.assertEqual(Installation.objects.count(), 5)
        branch.merge(user=operator)
        self.assertEqual(Assignment.objects.filter(pinned_version=new).count(), 3)
        reconcile(None)
        reconcile(None)
        self.assertEqual(Installation.objects.filter(artifact=new, status=Status.SIMULATED).count(), 3)
        self.assertEqual(Installation.objects.count(), 8)
