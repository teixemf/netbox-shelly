"""Reconcile application intent on main and process authorized operations."""
import ipaddress

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from .application_engine import (
    MAX_SCRIPTS, DeploymentError, apply, fingerprint, inspect_slots, inventory, prepare,
)
from .application_models import ApplicationOrigin, Deployment, Membership, Operation
from .application_sources import refresh_source
from .distribution import channel_targets, follow_sources, rollback_authorized
from .engine import LabTarget, require_identity
from .models import SHELLY_MANUFACTURER
from .parameters import ParameterError
from .rpc import RequestError, ShellyCliError


def lab_client(row, lab):
    if lab is None:
        return None
    keys = {row.application.identifier, f"app:{row.application_id}"}
    legacy = row.application.legacy_script
    if legacy:
        keys.add(legacy.slug if legacy.repository.legacy else f"{legacy.repository_id}:{legacy.path or legacy.slug}")
    if not lab.scripts.intersection(keys) or not row.device.primary_ip4:
        return None
    address = ipaddress.ip_interface(str(row.device.primary_ip4.address)).ip
    return lab.client() if str(address) == lab.address else None


def state(row, value, detail=""):
    row.state, row.detail, row.checked = value, str(detail)[:240], timezone.now()
    row.save(update_fields=("state", "detail", "checked"))


def observe(row, client, hardware_id):
    try:
        require_identity(client, hardware_id)
        scripts = inventory(client)
        if not row.slots:
            state(row, Deployment.State.ABSENT)
            return
        if any(record.get("hardware_id", hardware_id) != hardware_id for record in row.slots.values()):
            state(row, Deployment.State.DRIFT, _("The equipment identity differs from the stored installation."))
            return
        slots = inspect_slots(client, scripts, row.slots)
        expected = {item["id"] for item in row.installed.definition["components"]} if row.installed else set()
        if set(slots) != expected or any(
            not item.running or item.enabled != row.slots[key]["boot"] for key, item in slots.items()
        ):
            state(row, Deployment.State.DRIFT, _("The component runtime state differs from the deployment."))
        else:
            state(row, Deployment.State.INSTALLED)
    except RequestError:
        state(row, Deployment.State.OFFLINE, _("The device is unreachable."))
    except (DeploymentError, ShellyCliError, AttributeError, KeyError, TypeError) as exc:
        state(row, Deployment.State.DRIFT, str(exc) if isinstance(exc, DeploymentError)
              else _("The managed component state could not be verified."))


def finish(operation, result, detail=""):
    operation.state = result
    operation.detail = str(detail)[:240]
    operation.finished = timezone.now()
    operation.save(update_fields=("state", "detail", "finished"))


def execute(operation, targets, lab, directory):
    row = operation.deployment
    channels = [target.channel for target in targets]
    if row.state in (Deployment.State.CONFLICT, Deployment.State.INTERVENTION):
        finish(operation, Operation.State.BLOCKED, _("Resolve the channel conflict or device incident first."))
        return
    if row.device.device_type.manufacturer.name.casefold() != SHELLY_MANUFACTURER.casefold():
        finish(operation, Operation.State.BLOCKED, _("The device manufacturer is incompatible."))
        return
    if operation.action in (Operation.Action.INSTALL, Operation.Action.UPDATE) and (
        not row.desired_id or operation.revision_id != row.desired_id
    ):
        finish(operation, Operation.State.BLOCKED, _("The authorized revision changed."))
        return
    if (operation.action == Operation.Action.INSTALL and row.installed_id
            or operation.action == Operation.Action.UPDATE and not row.installed_id):
        finish(operation, Operation.State.BLOCKED, _("The requested action does not match the installation state."))
        return
    if operation.action == Operation.Action.UNINSTALL and channels and not all(c.auto_uninstall for c in channels):
        finish(operation, Operation.State.BLOCKED, _("The channel does not permit uninstallation."))
        return
    if row.application.archived and operation.action != Operation.Action.UNINSTALL:
        finish(operation, Operation.State.BLOCKED, _("The application is archived."))
        return
    revision = operation.revision
    if operation.action != Operation.Action.UNINSTALL and (
        revision is None or revision.application_id != row.application_id
    ):
        finish(operation, Operation.State.BLOCKED, _("The revision belongs to another application."))
        return
    if operation.action == Operation.Action.ROLLBACK:
        if not targets and revision.pk != row.installed_id and not row.operations.filter(
            revision=revision, state=Operation.State.COMPLETE,
        ).exists():
            finish(operation, Operation.State.BLOCKED, _("Only a previously installed revision can be restored without a channel."))
            return
        if not rollback_authorized(revision, targets):
            finish(operation, Operation.State.BLOCKED, _("This rollback requires a channel promotion first."))
            return
    try:
        payload = prepare(revision, row, directory)
        if len(payload) > MAX_SCRIPTS:
            raise DeploymentError(_("The application exceeds the supported number of script slots."))
    except (ParameterError, DeploymentError) as exc:
        finish(operation, Operation.State.BLOCKED, exc)
        return
    operation.fingerprint = fingerprint(payload)
    client = None if any(channel.simulate for channel in channels) else lab_client(row, lab)
    if any(channel.require_simulation for channel in channels) and not row.operations.filter(
        revision=revision, action=operation.action, fingerprint=operation.fingerprint, state=Operation.State.SIMULATED,
    ).exists():
        client = None
    operation.simulated = client is None
    operation.state = Operation.State.RUNNING
    operation.save(update_fields=("fingerprint", "simulated", "state"))
    if client is None:
        operation.components = [{"phase": "plan", "components": list(payload)}]
        operation.save(update_fields=("components",))
        finish(operation, Operation.State.SIMULATED)
        return

    def phase(name, components):
        operation.components.append({"phase": name, "components": components})
        operation.save(update_fields=("components",))

    try:
        result, slots, detail = apply(client, lab.hardware_id, row, revision, payload, phase)
    except RequestError:
        state(row, Deployment.State.OFFLINE, _("The device is unreachable."))
        finish(operation, Operation.State.BLOCKED, row.detail)
        return
    except (DeploymentError, ShellyCliError, AttributeError, KeyError, TypeError) as exc:
        finish(operation, Operation.State.BLOCKED, str(exc) if isinstance(exc, DeploymentError)
               else _("RPC preflight failed."))
        return

    with transaction.atomic():
        if result == Operation.State.COMPLETE:
            row.slots, row.installed = slots, revision
            if operation.action in (Operation.Action.ROLLBACK, Operation.Action.UNINSTALL):
                row.hold = True
            row.save(update_fields=("slots", "installed", "hold"))
            state(row, Deployment.State.INSTALLED if revision else Deployment.State.ABSENT)
        elif result == Operation.State.RESTORED:
            row.slots, row.hold = slots, True
            row.save(update_fields=("slots", "hold"))
            state(row, Deployment.State.BLOCKED, detail)
        else:
            row.hold = True
            row.save(update_fields=("hold",))
            state(row, Deployment.State.INTERVENTION, detail)
        finish(operation, result, detail)


def queue_automatic(row, targets, lab, directory):
    if row.hold or not row.desired or row.state in (Deployment.State.CONFLICT, Deployment.State.OFFLINE,
                                                    Deployment.State.INTERVENTION, Deployment.State.DRIFT):
        return
    channels = [target.channel for target in targets]
    action = Operation.Action.UPDATE if row.installed_id else Operation.Action.INSTALL
    if not all(channel.auto_update if row.installed_id else channel.auto_install for channel in channels):
        return
    try:
        signature = fingerprint(prepare(row.desired, row, directory))
    except ParameterError as exc:
        state(row, Deployment.State.BLOCKED, exc)
        return
    simulated = any(channel.simulate for channel in channels) or lab_client(row, lab) is None
    previous = row.operations.first()
    if (simulated and previous and previous.state == Operation.State.SIMULATED
            and previous.revision_id == row.desired_id and previous.fingerprint == signature):
        return
    if row.installed_id == row.desired_id and row.state == Deployment.State.INSTALLED:
        if signature == fingerprint_from_slots(row):
            return
    Operation.objects.create(deployment=row, revision=row.desired, action=action, actor="NetBox")


def fingerprint_from_slots(row):
    from .parameters import payload_fingerprint

    return payload_fingerprint(repr([
        (item["id"], row.slots[item["id"]]["fingerprint"], row.slots[item["id"]]["boot"])
        for item in row.installed.definition["components"] if item["id"] in row.slots
    ]))


def reconcile_applications(config):
    for source_id in ApplicationOrigin.objects.filter(source__isnull=False).values_list("source_id", flat=True).distinct():
        refresh_source(source_id)
    follow_sources()
    directory = config.get("secret_directory", "")
    lab = None if config["simulate"] else LabTarget.load(config["lab_file"], directory)
    for operation in Operation.objects.filter(state=Operation.State.RUNNING).select_related("deployment"):
        operation.deployment.hold = True
        operation.deployment.save(update_fields=("hold",))
        state(operation.deployment, Deployment.State.INTERVENTION, _("An operation was interrupted. Verify the device."))
        finish(operation, Operation.State.FAILED, operation.deployment.detail)
    desired_pairs = set()
    for device_id in Membership.objects.values_list("device_id", flat=True).distinct():
        desired_pairs.update((device_id, target.application_id) for target in channel_targets(device_id))
    for device_id, application_id in sorted(desired_pairs):
        Deployment.objects.get_or_create(device_id=device_id, application_id=application_id)
    rows = Deployment.objects.select_related(
        "device__device_type__manufacturer", "device__primary_ip4", "application__legacy_script__repository", "installed",
    )
    for row in rows:
        targets = list(channel_targets(row.device_id, row.application_id))
        revisions = {target.revision_id: target.revision for target in targets}
        row.desired = next(iter(revisions.values())) if len(revisions) == 1 else None
        row.save(update_fields=("desired",))
        if row.state != Deployment.State.INTERVENTION:
            if len(revisions) > 1:
                state(row, Deployment.State.CONFLICT, ", ".join(str(target.channel) for target in targets))
            elif not targets:
                state(row, Deployment.State.ORPHAN, _("No current channel authorizes this application."))
            elif row.device.device_type.manufacturer.name.casefold() != SHELLY_MANUFACTURER.casefold():
                state(row, Deployment.State.BLOCKED, _("The device manufacturer is incompatible."))
            elif not any(target.channel.simulate for target in targets) and (client := lab_client(row, lab)):
                observe(row, client, lab.hardware_id)
            elif row.state in (Deployment.State.UNKNOWN, Deployment.State.CONFLICT, Deployment.State.ORPHAN):
                state(row, Deployment.State.READY)
        queued = row.operations.filter(state=Operation.State.QUEUED).first()
        if queued is None and targets:
            queue_automatic(row, targets, lab, directory)
            queued = row.operations.filter(state=Operation.State.QUEUED).first()
        if queued is not None:
            queued.deployment = row
            execute(queued, targets, lab, directory)
