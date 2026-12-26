from unittest import TestCase

from netbox_shelly.engine import PreviousScript, install
from netbox_shelly.rpc import RequestError, ShellyCliError


class FakeShelly:
    hardware_id = "shelly-test"

    def __init__(self, slot_name="nbs-diagnostico"):
        self.slot_name = slot_name
        self.code = None
        self.running = False
        self.enabled = False
        self.fail_start = False
        self.fail_put = False
        self.offline = False
        self.calls = []

    def rpc(self, method, params=None):
        self.calls.append(method)
        if self.offline:
            raise RequestError("Offline")
        if method == "Shelly.GetDeviceInfo":
            return {"id": self.hardware_id, "gen": 2}
        if method == "Script.List":
            return {"scripts": [] if self.code is None else [{"id": 42, "name": self.slot_name}]}
        if method == "Script.Create":
            self.code = ""
            return {"id": 42}
        if method == "Script.GetCode":
            return {"data": self.code, "left": 0}
        if method == "Script.GetStatus":
            return {"running": self.running}
        if method == "Script.GetConfig":
            return {"enable": self.enabled}
        if method == "Script.SetConfig":
            self.enabled = params["config"]["enable"]
        if method == "Script.Start":
            if self.fail_start:
                self.fail_start = False
                raise ShellyCliError("Falha de arranque")
            self.running = True
        if method == "Script.Stop":
            self.running = False
        if method == "Script.Delete":
            self.code = None
        return {}

    def get(self, method, params):
        self.calls.append(method)
        self.code = (self.code if params["append"] else "") + params["code"]
        if self.fail_put:
            self.fail_put = False
            raise RequestError("Resposta perdida após escrita")
        return {"len": len(self.code.encode("utf-8"))}


class EngineTest(TestCase):
    def setUp(self):
        self.device = FakeShelly()

    def install(self, source, previous=None, before_write=lambda: True, hardware_id="shelly-test"):
        return install(self.device, hardware_id, "nbs-diagnostico", source, False, previous, before_write)

    def test_create_and_verify_utf8_chunks(self):
        source = 'print("' + 'é' * 640 + '");'
        self.assertEqual(self.install(source).status, "success")
        self.assertEqual(self.device.code, source)
        self.assertEqual(self.device.calls.count("Script.PutCode"), 2)
        self.assertTrue(self.device.running)

    def test_reject_wrong_identity_and_unowned_slot(self):
        self.assertEqual(self.install("2", hardware_id="shelly-other").status, "blocked")
        self.device.code = "manually installed"
        self.assertEqual(self.install("2").status, "blocked")
        self.assertNotIn("Script.PutCode", self.device.calls)

    def test_offline_and_stale_assignment_do_not_write(self):
        self.device.offline = True
        self.assertEqual(self.install("2").status, "pending")
        self.device.offline = False
        self.assertEqual(self.install("2", before_write=lambda: False).status, "superseded")
        self.assertNotIn("Script.Create", self.device.calls)

    def test_failed_upgrade_restores_previous_code_and_config(self):
        self.install("1")
        self.device.enabled = True
        self.device.fail_start = True
        outcome = self.install("2", PreviousScript(42, "1"))
        self.assertEqual(outcome.status, "restored")
        self.assertEqual(self.device.code, "1")
        self.assertTrue(self.device.enabled)
        self.assertTrue(self.device.running)

    def test_upload_with_lost_response_restores_previous_code(self):
        self.install("1")
        self.device.fail_put = True
        outcome = self.install("2", PreviousScript(42, "1"))
        self.assertEqual(outcome.status, "restored")
        self.assertEqual(self.device.code, "1")
        self.assertTrue(self.device.running)

    def test_failed_initial_install_removes_only_created_slot(self):
        self.device.fail_start = True
        self.assertEqual(self.install("1").status, "restored")
        self.assertIsNone(self.device.code)
