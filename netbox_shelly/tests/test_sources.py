from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from netbox_shelly.catalogue import git, sync
from netbox_shelly.jobs import ShellyReconciliation
from netbox_shelly.models import Assignment, Channel, Installation, Mapping, Repository, ScriptVersion
from .test_plugin import assignment, inventory


def setUpModule():
    from unittest import addModuleCleanup
    from unittest.mock import patch

    enabled = patch("netbox_shelly.views.legacy_write_allowed", return_value=True)
    enabled.start()
    addModuleCleanup(enabled.stop)


class SourceTest(TestCase):
    def test_configuration(self):
        self.assertFalse(Channel.objects.exists())
        self.client.force_login(get_user_model().objects.create_superuser("operator"))
        for section, data in (
            ("repositorios", {"name": "Exemplos", "url": "https://example.org/scripts.git",
                              "interval": 5, "include": "**/*.js", "enabled": "on"}),
            ("canais", {"name": "Sala de reuniões", "policy": "pin", "enabled": "on", "simulate": "on"}),
        ):
            url = reverse(f"plugins:netbox_shelly:{section}")
            self.assertRedirects(self.client.post(url, data), url)
        channel = Channel.objects.get()
        url = reverse("plugins:netbox_shelly:mapeamentos")
        data = {"repository": Repository.objects.get().pk, "channel": channel.pk, "kind": "tag",
                "ref": "release-3", "enabled": "on"}
        self.assertRedirects(self.client.post(url, data), url)
        self.assertContains(self.client.get(url), "release-3")
        edit = reverse("plugins:netbox_shelly:canais_edit", args=[channel.pk])
        self.assertEqual(self.client.post(edit, {"name": "Casa", "policy": "auto"}).status_code, 302)
        self.assertEqual(Mapping.objects.get().channel.name, "Casa")

    def test_offline_origin_distributes_imported_versions_and_recovers(self):
        items = inventory()
        items[-1].repository.mapping_set.all().delete()
        Repository.objects.filter(legacy=True).update(enabled=False)
        channel = Channel.objects.create(name="Oficina")
        with TemporaryDirectory() as directory:
            root = Path(directory)
            config = {"git_cache": root / "cache", "reconcile_enabled": True, "simulate": True, "legacy_catalogue": True}
            origins = []
            for name in ("alpha", "beta"):
                source = root / name
                source.mkdir()
                git(source, "init", "-b", "trunk")
                (source / "script.js").write_text(f'print("{name}");')
                (source / "tests").mkdir()
                (source / "tests/ignore.js").write_text("ignored")
                git(source, "add", ".")
                git(source, "-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-m", "init")
                repository = Repository.objects.create(name=name, url=str(source))
                Mapping.objects.create(repository=repository, channel=channel)
                origins.append(repository)

            with patch("netbox_shelly.jobs.plugin_settings", return_value=config):
                runner = Mock()
                with patch("netbox_shelly.jobs.LabTarget.load") as load:
                    ShellyReconciliation.run(runner, force=True)
                    load.assert_not_called()
                self.assertEqual(ScriptVersion.objects.count(), 2)
                for version in ScriptVersion.objects.all():
                    assignment((*items[:-1], version.script), version.script.repository.name, channel.pk, version)
                (root / "alpha").rename(root / "offline")
                ShellyReconciliation.run(runner, force=True)
                self.assertEqual(Installation.objects.count(), 2)
                Assignment.objects.all().update(start_on_boot=True)
                ShellyReconciliation.run(runner)
                self.assertEqual(Installation.objects.count(), 4)
                origins[0].refresh_from_db()
                self.assertTrue(origins[0].error)
                (root / "offline").rename(root / "alpha")
                ShellyReconciliation.run(runner, force=True)
                ShellyReconciliation.run(runner, force=True)
                self.assertEqual(Installation.objects.count(), 4)
                mapping = origins[0].mapping_set.get()
                mapping.kind = "branch"
                mapping.ref = "gone"
                mapping.save()
                Assignment.objects.all().update(start_on_boot=False)
                ShellyReconciliation.run(runner, force=True)
                self.assertEqual(Installation.objects.count(), 5)
                self.assertEqual(Installation.objects.first().artifact.script.repository, origins[1])

    def test_ref_selection_and_pruning(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "origin"
            source.mkdir()
            git(source, "init", "-b", "stable")
            (source / "script.js").write_text("print(1)")
            git(source, "add", ".")
            git(source, "-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-m", "first")
            git(source, "tag", "published")
            commit = git(source, "rev-parse", "HEAD").decode().strip()
            (source / "script.js").write_text("print(2)")
            git(source, "-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-am", "second")
            repository = Repository.objects.create(name="Externo", url=str(source))
            for kind, ref in [("tag", "published"), ("commit", commit), ("branch", "stable")]:
                channel = Channel.objects.create(name=kind)
                Mapping.objects.create(repository=repository, channel=channel, kind=kind, ref=ref)
            cache = root / "cache"
            self.assertEqual(len(sync(repository, cache)), 3)
            self.assertEqual(ScriptVersion.objects.filter(commit=commit).count(), 2)
            git(source, "tag", "-d", "published")
            valid = sync(repository, cache)
            self.assertEqual(len(valid), 2)
            self.assertTrue(Mapping.objects.get(kind="tag").error)
            self.assertEqual(ScriptVersion.objects.count(), 3)
