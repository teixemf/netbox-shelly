"""Coordinate Shelly components using persistent slot ownership and verified recovery."""
import hashlib
import re
from dataclasses import dataclass

from django.utils.crypto import constant_time_compare
from django.utils.translation import gettext as _

from .engine import configure, require_identity, stop
from .manifest import MAX_FILE, valid_value
from .parameters import ParameterError, payload_fingerprint, render_source, validate_parameters
from .rpc import ShellyCliError, read_code, upload_script_code

MAX_SCRIPTS = 10
FIRMWARE = re.compile(r"(\d{1,6})\.(\d{1,6})\.(\d{1,6})")


class DeploymentError(ValueError):
    pass


@dataclass
class ComponentState:
    slot: int
    name: str
    code: str
    enabled: bool
    running: bool


def prepare(revision, deployment, secret_directory):
    if revision is None:
        return {}
    definition = revision.definition
    specs = definition["parameters"]
    validate_parameters(deployment.parameters, deployment.credential_refs)
    values = deployment.parameters.copy()
    references = deployment.credential_refs
    if not definition.get("legacy_parameters"):
        if (values.keys() | references.keys()) - specs.keys():
            raise ParameterError(_("An equipment parameter is not declared by this revision."))
        for key, spec in specs.items():
            if key not in values and "default" in spec:
                values[key] = spec["default"]
            exists = key in values or key in references
            if (exists and (key in references) != spec.get("secret", False)
                    or key in values and not valid_value(values[key], spec["type"])
                    or not exists and spec.get("required", False)):
                raise ParameterError(_("An equipment parameter is missing or has the wrong type."))
    payload = {}
    for component in definition["components"]:
        rendered, _signature = render_source(component["code"], values, references, secret_directory)
        if len(rendered.encode("utf-8")) > MAX_FILE:
            raise ParameterError(_("The application snapshot exceeds the size limit."))
        boot = deployment.boot_overrides.get(component["id"], component["start_on_boot"]) if definition.get(
            "legacy_parameters",
        ) else component["start_on_boot"]
        payload[component["id"]] = rendered, boot
    return payload


def fingerprint(payload):
    fingerprints = [(key, payload_fingerprint(source), boot) for key, (source, boot) in payload.items()]
    return payload_fingerprint(repr(fingerprints))


def slot_name(application_id, identifier):
    return f"nbs-app-{application_id}-{hashlib.sha256(identifier.encode()).hexdigest()[:12]}"


def validate_compatibility(info, requirements):
    if requirements.get("models") and info.get("model") not in requirements["models"]:
        raise DeploymentError(_("The Shelly model is incompatible."))
    if requirements.get("generations") and info.get("gen") not in requirements["generations"]:
        raise DeploymentError(_("The Shelly generation is incompatible."))
    minimum = requirements.get("min_firmware")
    if minimum:
        version = FIRMWARE.fullmatch(str(info.get("ver", "")).split("-", 1)[0])
        if version is None or tuple(map(int, version.groups())) < tuple(map(int, minimum.split("."))):
            raise DeploymentError(_("The minimum firmware version cannot be confirmed."))


def inventory(client):
    scripts = client.rpc("Script.List")["scripts"]
    entries = {item["id"]: item["name"] for item in scripts}
    if len(entries) != len(scripts) or any(type(slot) is not int or not isinstance(name, str) for slot, name in entries.items()):
        raise DeploymentError(_("Invalid script inventory."))
    return entries


def inspect_slots(client, scripts, owned):
    states = {}
    for key, record in owned.items():
        slot = record["slot"]
        if scripts.get(slot) != record["name"]:
            raise DeploymentError(_("A managed component is missing or changed identity."))
        code = read_code(client, slot)
        if not constant_time_compare(payload_fingerprint(code), record["fingerprint"]):
            raise DeploymentError(_("Managed component code was modified externally."))
        states[key] = ComponentState(
            slot, record["name"], code,
            bool(client.rpc("Script.GetConfig", {"id": slot})["enable"]),
            bool(client.rpc("Script.GetStatus", {"id": slot})["running"]),
        )
    return states


def remember(states, hardware_id):
    return {key: {"slot": state.slot, "name": state.name, "fingerprint": payload_fingerprint(state.code),
                  "boot": state.enabled, "hardware_id": hardware_id} for key, state in states.items()}


def restore(client, original, created, removed, hardware_id):
    require_identity(client, hardware_id)
    current = inventory(client)
    for slot, name in reversed(list(created.items())):
        if current.get(slot) != name:
            raise DeploymentError(_("A slot changed identity during recovery."))
        stop(client, slot)
        client.rpc("Script.Delete", {"id": slot})
    recovered = {}
    for key, state in original.items():
        if key in removed or state.slot not in current:
            if state.name in inventory(client).values():
                raise DeploymentError(_("A conflicting slot prevents recovery."))
            slot = client.rpc("Script.Create", {"name": state.name})["id"]
        else:
            slot = state.slot
            if current.get(slot) != state.name:
                raise DeploymentError(_("A slot changed identity during recovery."))
        stop(client, slot)
        upload_script_code(client, slot, state.code)
        recovered[key] = ComponentState(slot, state.name, state.code, state.enabled, state.running)
    for state in recovered.values():
        configure(client, state.slot, state.enabled, state.running)
    return remember(recovered, hardware_id)


def apply(client, hardware_id, deployment, revision, payload, phase):
    """Return verified slot ownership, or a verified compensation result."""
    require_identity(client, hardware_id)
    info = client.rpc("Shelly.GetDeviceInfo")
    validate_compatibility(info, revision.definition["compatibility"] if revision else {})
    existing = inventory(client)
    if any(record.get("hardware_id", hardware_id) != hardware_id for record in deployment.slots.values()):
        raise DeploymentError(_("The equipment identity differs from the stored installation."))
    installed_order = [component["id"] for component in deployment.installed.definition["components"]] if deployment.installed else []
    ordered_slots = {identifier: deployment.slots[identifier] for identifier in installed_order if identifier in deployment.slots}
    ordered_slots.update({key: record for key, record in deployment.slots.items() if key not in ordered_slots})
    original = inspect_slots(client, existing, ordered_slots)
    names = {key: original[key].name if key in original else slot_name(deployment.application_id, key) for key in payload}
    if any(name in existing.values() and key not in original for key, name in names.items()):
        raise DeploymentError(_("A component name collides with an unmanaged script."))
    capacity = info.get("max_scripts", MAX_SCRIPTS)
    if type(capacity) is not int or capacity < 0:
        raise DeploymentError(_("The available script capacity could not be determined."))
    if len(existing) + len(payload.keys() - original.keys()) > capacity:
        raise DeploymentError(_("Insufficient script capacity for a coordinated update."))

    created, removed, updated = {}, set(), {}
    phase("stop", list(original))
    try:
        for state in reversed(list(original.values())):
            stop(client, state.slot)
        phase("write", list(payload))
        for key, (source, boot) in payload.items():
            if key in original:
                slot = original[key].slot
            else:
                slot = client.rpc("Script.Create", {"name": names[key]})["id"]
                created[slot] = names[key]
            upload_script_code(client, slot, source)
            updated[key] = ComponentState(slot, names[key], source, boot, True)
        phase("start", list(updated))
        for state in updated.values():
            configure(client, state.slot, state.enabled, True)
        phase("remove", list(original.keys() - updated.keys()))
        for key in reversed(list(original)):
            if key not in updated:
                client.rpc("Script.Delete", {"id": original[key].slot})
                removed.add(key)
        current = inventory(client)
        if any(original[key].slot in current for key in removed):
            raise DeploymentError(_("A removed component is still present."))
        verified = inspect_slots(client, current, remember(updated, hardware_id))
        if any(not state.running or state.enabled != updated[key].enabled for key, state in verified.items()):
            raise DeploymentError(_("A component failed the final runtime check."))
        return "complete", remember(verified, hardware_id), ""
    except (ShellyCliError, DeploymentError, AttributeError, KeyError, TypeError):
        phase("recover", list(original))
        try:
            restored = restore(client, original, created, removed, hardware_id)
            final_inventory = inventory(client)
            unmanaged = {slot: name for slot, name in existing.items()
                         if slot not in {state.slot for state in original.values()}}
            if final_inventory != {**unmanaged, **{record["slot"]: record["name"] for record in restored.values()}}:
                raise DeploymentError(_("The script inventory changed during recovery."))
            checked = inspect_slots(client, final_inventory, restored)
            if set(checked) != set(original) or any(
                (state.enabled, state.running) != (original[key].enabled, original[key].running)
                for key, state in checked.items()
            ):
                raise DeploymentError(_("Recovery verification failed."))
            return "restored", restored, str(_("The previous components were restored and verified."))
        except (ShellyCliError, DeploymentError, AttributeError, KeyError, TypeError):
            return "failed", deployment.slots, str(_("Recovery could not be verified. Inspect the device."))
