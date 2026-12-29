"""Instalação de laboratório com recuperação do último código confirmado."""
from dataclasses import dataclass, field
import ipaddress
import json
from pathlib import Path
import time

from django.utils.crypto import constant_time_compare

from .parameters import payload_fingerprint, read_secret

from .rpc import RequestError, ShellyCliError, ShellyRpcClient, read_code, upload_script_code


@dataclass(frozen=True)
class LabTarget:
    hardware_id: str
    address: str
    scripts: frozenset
    user: str | None = None
    password: str | None = field(default=None, repr=False)

    @classmethod
    def load(cls, filename, secret_directory=""):
        if not filename:
            return None
        data = json.loads(Path(filename).read_text(encoding="utf-8"))
        address = str(ipaddress.IPv4Address(data["address"]))
        hardware_id, scripts = data["hardware_id"], data["scripts"]
        user, password = data.get("user"), data.get("password")
        if "password_ref" in data:
            if "password" in data:
                raise ValueError("Usa um método para a senha de laboratório.")
            password = read_secret(secret_directory, data["password_ref"])
        if not isinstance(hardware_id, str) or not hardware_id or len(hardware_id) > 80:
            raise ValueError("Identidade de laboratório inválida.")
        if not isinstance(scripts, list) or not scripts or any(not isinstance(s, str) for s in scripts):
            raise ValueError("Lista de scripts de laboratório inválida.")
        if any(value is not None and not isinstance(value, str) for value in (user, password)):
            raise ValueError("Credenciais de laboratório inválidas.")
        return cls(hardware_id, address, frozenset(scripts), user, password)

    def client(self):
        return ShellyRpcClient(self.address, self.user, self.password)


@dataclass(frozen=True)
class PreviousScript:
    slot: int
    source: str
    fingerprint: str = ""


@dataclass(frozen=True)
class Outcome:
    status: str
    detail: str = ""
    slot: int | None = None


def require_identity(client, hardware_id):
    info = client.rpc("Shelly.GetDeviceInfo")
    if info.get("id") != hardware_id or info.get("gen") not in (2, 3, 4):
        raise ShellyCliError("Identidade ou geração do Shelly incompatível.")


def get_slot(client, name):
    scripts = client.rpc("Script.List")["scripts"]
    slots = [script["id"] for script in scripts if script["name"] == name]
    if len(slots) > 1:
        raise ShellyCliError("Há vários scripts com o nome reservado.")
    return slots[0] if slots else None


def stop(client, slot):
    if client.rpc("Script.GetStatus", {"id": slot}).get("running"):
        client.rpc("Script.Stop", {"id": slot})


def configure(client, slot, enable, running):
    if running:
        client.rpc("Script.Start", {"id": slot})
    for attempt in range(5):
        status = client.rpc("Script.GetStatus", {"id": slot})
        if status.get("errors"):
            raise ShellyCliError("O script reportou um erro de execução.")
        if status.get("running") is running:
            break
        if attempt < 4:
            time.sleep(0.2)
    else:
        raise ShellyCliError("O script não passou a verificação de execução.")
    client.rpc("Script.SetConfig", {"id": slot, "config": {"enable": enable}})
    if client.rpc("Script.GetConfig", {"id": slot}).get("enable") != enable:
        raise ShellyCliError("O estado de arranque não corresponde à configuração.")


def install(client, hardware_id, name, source, start_on_boot, previous, before_write):
    params = {}
    try:
        require_identity(client, hardware_id)
        slot = get_slot(client, name)
        if slot is not None and (previous is None or previous.slot != slot):
            raise ShellyCliError("O slot remoto não pertence a esta associação.")
        if slot is None:
            previous = None
        if previous:
            previous_code = read_code(client, slot)
            matches = (
                constant_time_compare(payload_fingerprint(previous_code), previous.fingerprint)
                if previous.fingerprint else previous_code == previous.source
            )
            if not matches:
                raise ShellyCliError("O código remoto mudou desde a última confirmação.")
            params = {"id": slot}
            previous_running = bool(client.rpc("Script.GetStatus", params).get("running"))
            previous_enabled = client.rpc("Script.GetConfig", params)["enable"]
            if source == previous_code and previous_enabled == start_on_boot and previous_running:
                return Outcome("success", slot=slot)
    except RequestError as exc:
        return Outcome("pending", str(exc))
    except ShellyCliError as exc:
        return Outcome("blocked", str(exc))
    except (AttributeError, KeyError, TypeError):
        return Outcome("blocked", "Resposta RPC incompatível.")

    if not before_write():
        return Outcome("superseded", "A configuração entretanto mudou.")

    try:
        if slot is None:
            slot = client.rpc("Script.Create", {"name": name})["id"]
            params = {"id": slot}
        else:
            stop(client, slot)
            if previous_enabled:
                client.rpc("Script.SetConfig", {"id": slot, "config": {"enable": False}})
        upload_script_code(client, slot, source)
        configure(client, slot, start_on_boot, running=True)
        return Outcome("success", slot=slot)
    except (ShellyCliError, AttributeError, KeyError, TypeError):
        try:
            require_identity(client, hardware_id)
            if slot is None or get_slot(client, name) != slot:
                return Outcome("failed", "Não foi possível confirmar o slot após a falha.")
            stop(client, slot)
            if previous:
                if client.rpc("Script.GetConfig", params).get("enable"):
                    client.rpc("Script.SetConfig", {"id": slot, "config": {"enable": False}})
                upload_script_code(client, slot, previous_code)
                configure(client, slot, previous_enabled, previous_running)
                return Outcome("restored", "A actualização falhou e o estado anterior foi reposto.", slot)
            client.rpc("Script.Delete", params)
            if get_slot(client, name) is not None:
                raise ShellyCliError("Ainda existe um slot com este nome.")
            return Outcome("restored", "A instalação inicial falhou e o slot criado foi removido.")
        except (ShellyCliError, AttributeError, KeyError, TypeError):
            return Outcome("failed", "O restauro falhou. Verifica o equipamento.")
