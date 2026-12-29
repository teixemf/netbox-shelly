import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from dcim.models import Interface
from ipam.models import IPAddress

from netbox_shelly.engine import LabTarget
from netbox_shelly.jobs import reconcile
from netbox_shelly.models import Installation, Mapping, Status
from netbox_shelly.parameters import render_source

from .test_engine import FakeShelly
from .test_plugin import assignment, inventory, publish


def setUpModule():
    from unittest import addModuleCleanup
    from unittest.mock import patch

    enabled = patch("netbox_shelly.views.legacy_write_allowed", return_value=True)
    enabled.start()
    addModuleCleanup(enabled.stop)


class DeviceParametersTest(TestCase):
    def setUp(self):
        items = inventory()
        self.version = publish(items[-1], "dev", "1")
        self.row = assignment(items, "configuravel", "dev")
        self.valid = set(Mapping.objects.values_list("repository_id", "channel_id"))

    def test_assignment_form_parameters_and_secret_reference(self):
        self.client.force_login(get_user_model().objects.create_superuser("operator"))
        url = reverse("plugins:netbox_shelly:assignment_edit", args=[self.row.pk])
        data = {"channel": "dev", "policy": "auto", "enabled": "on",
                "parameters": '{"interval":10}', "credential_refs": '{"token":"http-token"}'}
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.row.refresh_from_db()
        self.assertEqual(self.row.parameters, {"interval": 10})
        self.assertEqual(self.row.credential_refs, {"token": "http-token"})
        response = self.client.post(url, {**data, "credential_refs": '{"token":"../bad"}'})
        self.assertContains(response, "nomes simples de ficheiro")
        self.row.refresh_from_db()
        self.assertEqual(self.row.credential_refs, {"token": "http-token"})

    def test_missing_and_rotated_secret_in_simulation(self):
        self.row.parameters = {"interval": 10}
        self.row.credential_refs = {"token": "http-token"}
        self.row.save()
        with TemporaryDirectory() as directory:
            reconcile(None, self.valid, secret_directory=directory)
            reconcile(None, self.valid, secret_directory=directory)
            self.assertEqual(Installation.objects.get().status, Status.PENDING)
            secret = Path(directory, "http-token")
            secret.write_text("test-first")
            reconcile(None, self.valid, secret_directory=directory)
            reconcile(None, self.valid, secret_directory=directory)
            self.assertEqual(Installation.objects.filter(status=Status.SIMULATED).count(), 1)
            secret.write_text("test-second")
            reconcile(None, self.valid, secret_directory=directory)
            self.assertEqual(Installation.objects.filter(status=Status.SIMULATED).count(), 2)
            self.assertEqual(Installation.objects.filter(status=Status.SUPERSEDED).count(), 1)
            self.assertNotIn("test-second", str(list(Installation.objects.values())))

    def test_parameterized_install_restores_previous_payload_after_failure(self):
        interface = Interface.objects.create(device=self.row.device, name="eth0", type="1000base-t")
        address = IPAddress.objects.create(address="192.0.2.10/24", assigned_object=interface)
        self.row.device.primary_ip4 = address
        self.row.device.save()
        self.row.parameters = {"name": '\";\n€'}
        self.row.credential_refs = {"token": "http-token"}
        self.row.save()
        fake = FakeShelly(slot_name=f"nbs-{self.row.script.slug}")
        lab = LabTarget(fake.hardware_id, "192.0.2.10", frozenset([self.row.script.slug]))
        with TemporaryDirectory() as directory, patch.object(LabTarget, "client", return_value=fake):
            secret = Path(directory, "http-token")
            secret.write_text("test-first\n")
            reconcile(lab, self.valid, secret_directory=directory)
            self.assertEqual(Installation.objects.get().status, Status.SUCCESS)
            original = fake.code
            self.assertEqual(original, render_source(
                self.version.source, self.row.parameters, self.row.credential_refs, directory,
            )[0])
            parameters_literal = original.splitlines()[0].removeprefix("let SHELLY_PARAMS = JSON.parse(").removesuffix(");")
            self.assertEqual(json.loads(json.loads(parameters_literal)), {"name": '\";\n€', "token": "test-first"})

            secret.write_text("test-second")
            fake.fail_start = True
            reconcile(lab, self.valid, secret_directory=directory)
            self.assertEqual(Installation.objects.first().status, Status.RESTORED)
            self.assertEqual(fake.code, original)

    def test_assignment_credentials_require_separate_permission(self):
        from core.models import ObjectType
        from dcim.models import Device
        from users.models import ObjectPermission

        self.row.credential_refs = {"token": "original"}
        self.row.save()
        user = get_user_model().objects.create_user("device-editor")
        permission = ObjectPermission.objects.create(name="Editar associações", actions=["view", "change"])
        permission.object_types.add(ObjectType.objects.get_for_model(type(self.row)), ObjectType.objects.get_for_model(Device))
        permission.users.add(user)
        self.client.force_login(user)

        url = reverse("plugins:netbox_shelly:assignment_edit", args=[self.row.pk])
        data = {"channel": "dev", "policy": "auto", "enabled": "on", "credential_refs": '{"token":"replacement"}'}
        self.assertEqual(self.client.post(url, data).status_code, 403)
        permission = ObjectPermission.objects.create(name="Gerir credenciais", actions=["use_credentials"])
        permission.object_types.add(ObjectType.objects.get_for_model(type(self.row)))
        permission.users.add(user)

        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.row.refresh_from_db()
        self.assertEqual(self.row.credential_refs, {"token": "replacement"})
