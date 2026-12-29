from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import Mock, patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from netbox_shelly.catalogue import git, sync, target_for
from netbox_shelly.jobs import ShellyReconciliation
from netbox_shelly.models import Channel, Installation, Mapping, Promotion, Script, ScriptVersion, Status

from .test_plugin import assignment, inventory, publish, run_cycle


def setUpModule():
    from unittest import addModuleCleanup
    from unittest.mock import patch

    enabled = patch("netbox_shelly.views.legacy_write_allowed", return_value=True)
    enabled.start()
    addModuleCleanup(enabled.stop)


class PromotionTest(TestCase):
    def setUp(self):
        self.items = inventory()
        self.script = self.items[-1]
        self.user = get_user_model().objects.create_superuser("operator")
        self.client.force_login(self.user)

    def test_promote_and_restore_with_origin_offline(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            origin = root / "origin"
            origin.mkdir()
            git(origin, "init", "-b", "trunk")
            script_file = origin / "script.js"
            script_file.write_text("print('1')")
            git(origin, "add", ".")
            git(origin, "-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-m", "v1")
            repository = self.script.repository
            repository.url = str(origin)
            repository.manifest = repository.legacy = False
            repository.save()
            for mapping in repository.mapping_set.all():
                mapping.kind = Mapping.Kind.DEFAULT
                mapping.ref = ""
                mapping.releases = False
                mapping.save()
            cache = root / "cache"
            sync(repository, cache)
            script = Script.objects.get(path="script.js")
            first = ScriptVersion.objects.get(script=script, channel_id="prd")
            script_file.write_text("print('2')")
            git(origin, "-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-am", "v2")
            Mapping.objects.filter(channel_id="prd").update(kind=Mapping.Kind.COMMIT, ref=first.commit)
            sync(repository, cache)
            second = ScriptVersion.objects.get(script=script, channel_id="dev", current=True)
            self.assertNotEqual(first.commit, second.commit)
            auto = assignment((*self.items[:-1], script), "auto", "prd")
            pinned = assignment((*self.items[:-1], script), "fixa", "prd", first)
            origin.rename(root / "offline")

            url = reverse("plugins:netbox_shelly:promote", args=[second.pk])
            response = self.client.post(url, {"channel": "prd"})
            self.assertContains(response, "Confirma a alteração na main")
            self.assertFalse(Promotion.objects.exists())
            token = response.context["confirmation"]
            self.assertEqual(self.client.post(url, {"channel": "prd", "confirm": token}).status_code, 302)
            entry = Promotion.objects.get()
            self.assertEqual((entry.artifact, entry.previous, entry.actor), (second, first, "operator"))
            self.assertContains(self.client.get(reverse("plugins:netbox_shelly:promotions")), "Repor versão anterior")

            runner = Mock()
            config = {"git_cache": cache, "reconcile_enabled": True, "simulate": True, "legacy_catalogue": True}
            with patch("netbox_shelly.jobs.plugin_settings", return_value=config):
                ShellyReconciliation.run(runner, force=True)
                self.assertEqual(Installation.objects.get(assignment_id=auto.pk).artifact, second)
                self.assertEqual(Installation.objects.get(assignment_id=auto.pk).channel_id, "prd")
                self.assertEqual(Installation.objects.get(assignment_id=pinned.pk).artifact, first)
                url = reverse("plugins:netbox_shelly:restore_previous", args=[entry.pk])
                response = self.client.post(url)
                token = response.context["confirmation"]
                self.assertEqual(self.client.post(url, {"confirm": token}).status_code, 302)
                self.assertEqual(Promotion.objects.first().action, Promotion.Action.RESTORE)
                ShellyReconciliation.run(runner, force=True)
                ShellyReconciliation.run(runner, force=True)

            history = Installation.objects.filter(assignment_id=auto.pk)
            self.assertEqual(list(history.values_list("artifact_id", "status")),
                             [(first.pk, Status.SIMULATED), (second.pk, Status.SIMULATED)])
            self.assertEqual(Installation.objects.filter(assignment_id=pinned.pk).count(), 1)
            repository.refresh_from_db()
            self.assertTrue(repository.error)
            (root / "offline").rename(origin)
            Mapping.objects.filter(channel_id="prd").update(kind=Mapping.Kind.DEFAULT, ref="")
            with patch("netbox_shelly.jobs.plugin_settings", return_value=config):
                ShellyReconciliation.run(runner, force=True)
            self.assertEqual(ScriptVersion.objects.get(script=script, channel_id="prd", current=True).commit,
                             second.commit)
            self.assertEqual(target_for(auto), first)
            self.assertEqual(history.count(), 2)

    def test_channel_can_use_only_promoted_versions(self):
        channel = Channel.objects.create(name="Oficina", confirmation=False)
        version = publish(self.script, "dev", "1")
        url = reverse("plugins:netbox_shelly:promote", args=[version.pk])
        self.assertEqual(self.client.post(url, {"channel": channel.pk}).status_code, 302)
        row = assignment(self.items, "oficina", channel.pk)
        row.full_clean()
        run_cycle(None)
        self.assertEqual(Installation.objects.get().artifact, version)


@skipUnless("netbox_branching" in settings.PLUGINS, "Branching não instalado")
class PromotionBranchTest(TransactionTestCase):
    databases = "__all__"

    def test_branch_promotion_activates_at_merge(self):
        from netbox_branching.models import Branch
        from netbox_branching.utilities import activate_branch

        items = inventory()
        script = items[-1]
        old = publish(script, "prd", "1")
        second = publish(script, "dev", "2")
        third = publish(script, "tst", "3")
        row = assignment(items, "auto", "prd")
        operator = get_user_model().objects.create_superuser("branch-operator")
        self.client.force_login(operator)

        branch = Branch(name="Promoção de teste")
        branch.save(provision=False)
        branch.provision(user=operator)
        self.addCleanup(branch.deprovision)
        branch.refresh_from_db()
        url = reverse("plugins:netbox_shelly:promote", args=[second.pk])
        response = self.client.post(f"{url}?_branch={branch.schema_id}", {"channel": "prd"})
        self.assertEqual(response.status_code, 302, response.content[:2000])
        with activate_branch(branch):
            self.assertEqual(target_for(row), second)
        self.assertFalse(Promotion.objects.exists())
        run_cycle(None)
        self.assertEqual(Installation.objects.get().artifact, old)

        Promotion.objects.create(script=script, channel_id="prd", artifact=third,
                                 previous=old, action=Promotion.Action.PROMOTE, actor="outra pessoa")
        self.assertEqual(target_for(row), third)
        branch.merge(user=operator)
        self.assertEqual(target_for(row), second)
        run_cycle(None)
        run_cycle(None)
        self.assertEqual(list(Installation.objects.values_list("artifact_id", flat=True)), [second.pk, old.pk])


    def test_merge_keeps_promotion_pending_on_protected_channel(self):
        from netbox_branching.models import Branch
        from netbox_branching.utilities import activate_branch

        items = inventory()
        script = items[-1]
        Channel.objects.filter(pk="prd").update(approval=True)
        old = publish(script, "prd", "1")
        new = publish(script, "dev", "2")
        row = assignment(items, "protected", "prd")
        operator = get_user_model().objects.create_superuser("branch-requester")
        self.client.force_login(operator)

        branch = Branch(name="Pedido de promoção")
        branch.save(provision=False)
        branch.provision(user=operator)
        self.addCleanup(branch.deprovision)
        branch.refresh_from_db()
        url = reverse("plugins:netbox_shelly:promote", args=[new.pk])
        self.assertEqual(self.client.post(f"{url}?_branch={branch.schema_id}", {"channel": "prd"}).status_code, 302)
        with activate_branch(branch):
            draft = Promotion.objects.get()
            self.assertEqual(draft.review, Promotion.Review.PENDING)
            review_url = reverse("plugins:netbox_shelly:review_promotion", args=[draft.pk])
        response = self.client.post(f"{review_url}?_branch={branch.schema_id}", {"decision": "approved"})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Promotion.objects.exists())

        branch.merge(user=operator)
        self.assertEqual(Promotion.objects.get().review, Promotion.Review.PENDING)
        self.assertEqual(target_for(row), old)


class ApprovalTest(TestCase):
    def test_pending_decisions_require_another_operator(self):
        items = inventory()
        script = items[-1]
        Channel.objects.filter(pk="prd").update(approval=True, confirmation=False)
        old = publish(script, "prd", "1")
        second = publish(script, "dev", "2")
        third = publish(script, "tst", "3")
        row = assignment(items, "approvals", "prd")
        operator = get_user_model().objects.create_superuser("requester")
        reviewer = get_user_model().objects.create_superuser("reviewer")

        self.client.force_login(operator)
        url = reverse("plugins:netbox_shelly:promote", args=[second.pk])
        self.assertEqual(self.client.post(url, {"channel": "prd"}).status_code, 302)
        entry = Promotion.objects.get()
        self.assertEqual(entry.review, Promotion.Review.PENDING)
        self.assertEqual(target_for(row), old)
        run_cycle(None)
        self.assertEqual(Installation.objects.get().artifact, old)
        review_url = reverse("plugins:netbox_shelly:review_promotion", args=[entry.pk])
        self.assertEqual(self.client.post(review_url, {"decision": "approved"}).status_code, 403)

        url = reverse("plugins:netbox_shelly:promote", args=[third.pk])
        self.assertEqual(self.client.post(url, {"channel": "prd"}).status_code, 302)
        conflicting = Promotion.objects.get(artifact=third)
        self.client.force_login(reviewer)
        self.assertContains(self.client.get(reverse("plugins:netbox_shelly:promotions")), "Aprovar")
        self.assertEqual(self.client.post(review_url, {"decision": "approved"}).status_code, 302)
        entry.refresh_from_db()
        self.assertEqual(entry.reviewer, "reviewer")
        self.assertEqual(entry.review, Promotion.Review.APPROVED)
        self.assertEqual(target_for(row), second)

        review_url = reverse("plugins:netbox_shelly:review_promotion", args=[conflicting.pk])
        self.client.post(review_url, {"decision": "approved"})
        conflicting.refresh_from_db()
        self.assertEqual(conflicting.review, Promotion.Review.PENDING)
        self.assertEqual(self.client.post(review_url, {"decision": "rejected"}).status_code, 302)
        conflicting.refresh_from_db()
        self.assertEqual(conflicting.review, Promotion.Review.REJECTED)
        self.assertEqual(target_for(row), second)

        self.client.force_login(operator)
        restore_url = reverse("plugins:netbox_shelly:restore_previous", args=[entry.pk])
        self.assertEqual(self.client.post(restore_url).status_code, 302)
        restoration = Promotion.objects.get(action=Promotion.Action.RESTORE)
        self.assertEqual(restoration.review, Promotion.Review.PENDING)
        self.assertEqual(target_for(row), second)
        self.client.force_login(reviewer)
        review_url = reverse("plugins:netbox_shelly:review_promotion", args=[restoration.pk])
        self.assertEqual(self.client.post(review_url, {"decision": "approved"}).status_code, 302)
        self.assertEqual(target_for(row), old)
