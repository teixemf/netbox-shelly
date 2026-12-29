from datetime import timedelta
from contextlib import contextmanager
import ipaddress

from django.conf import settings
from django.utils import timezone
from django.db import DEFAULT_DB_ALIAS, connection, router
from django.db.models import Exists, OuterRef
from netbox.jobs import JobRunner, system_job

from .catalogue import CatalogueError, sync, target_for
from .engine import LabTarget, Outcome, PreviousScript, install
from .models import Assignment, Installation, Mapping, Repository, Status
from .parameters import ParameterError, render_source


def plugin_settings():
    return settings.PLUGINS_CONFIG["netbox_shelly"]


@contextmanager
def main_lock():
    # O lock de sessão cobre também o I/O RPC, sem manter uma transacção aberta.
    if router.db_for_read(Assignment) != DEFAULT_DB_ALIAS:
        raise RuntimeError("Os jobs Shelly só podem correr na main.")
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_schema()")
        if cursor.fetchone()[0] != "public":
            raise RuntimeError("Os jobs Shelly só podem correr na main.")
        cursor.execute("SELECT pg_try_advisory_lock(631745012)")
        acquired = cursor.fetchone()[0]
    try:
        yield acquired
    finally:
        if acquired:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(631745012)")


def hardware_for(row, lab):
    if not lab or row.channel.simulate:
        return None
    script = row.script
    lab_key = script.slug if script.repository.legacy else f"{script.repository_id}:{script.path or script.slug}"
    if lab_key not in lab.scripts:
        return None
    primary = row.device.primary_ip4
    if primary and str(ipaddress.ip_interface(str(primary.address)).ip) == lab.address:
        return lab
    return None


def finish(attempt, outcome):
    if (attempt.status, attempt.detail, attempt.remote_slot) == (
            outcome.status, outcome.detail, outcome.slot):
        return
    attempt.status = outcome.status
    attempt.detail = outcome.detail
    attempt.remote_slot = outcome.slot
    attempt.save(update_fields=["status", "detail", "remote_slot", "updated"])


def reconcile(lab, valid, logger=None, *, secret_directory=""):
    # Se um worker terminou a meio de uma escrita, a próxima execução deixa-a para revisão.
    for attempt in Installation.objects.filter(status=Status.RUNNING):
        finish(attempt, Outcome(Status.FAILED, "A execução foi interrompida. Verifica o equipamento."))
    assignments = Assignment.objects.filter(enabled=True, channel__enabled=True, script__repository__enabled=True).select_related(
        "device__primary_ip4", "script__repository", "channel", "pinned_version",
    ).annotate(has_mapping=Exists(Mapping.objects.filter(
        repository_id=OuterRef("script__repository_id"), channel_id=OuterRef("channel_id"),
    )))
    for row in assignments.iterator():
        if (row.script.repository_id, row.channel_id) in valid or not row.has_mapping:
            reconcile_one(row, lab, promotion_only=not row.has_mapping, secret_directory=secret_directory)
    if logger:
        logger.info("Reconciliação Shelly concluída.")


def reconcile_one(row, lab, *, promotion_only=False, secret_directory=""):
    artifact = target_for(row, promotion_only=promotion_only)
    if artifact is None or artifact.script_id != row.script_id:
        return
    hardware = hardware_for(row, lab)
    simulated = hardware is None
    attempts = Installation.objects.filter(assignment_id=row.pk, simulated=simulated)
    hardware_id = "" if simulated else hardware.hardware_id

    # As suspensões de uma escrita real aplicam-se à associação enquanto não forem resolvidas.
    if attempts.filter(status__in=(Status.RESTORED, Status.FAILED), resumed_at__isnull=True).exists():
        return

    payload_error = ""
    try:
        source, fingerprint = render_source(artifact.source, row.parameters, row.credential_refs, secret_directory)
    except ParameterError as exc:
        payload_error = str(exc)
        source, fingerprint = "", ""

    latest = attempts.select_related("artifact").first()
    matches = (
        latest and latest.artifact_id == artifact.pk and latest.start_on_boot == row.start_on_boot
        and (latest.channel_id or latest.artifact.channel_id) == row.channel_id
        and latest.payload_fingerprint == fingerprint
        and (not payload_error or (latest.status == Status.PENDING and latest.detail == payload_error))
        and latest.hardware_id == hardware_id and not latest.resumed_at
    )
    if matches and latest.status in (Status.SUCCESS, Status.SIMULATED, Status.BLOCKED):
        return
    if latest and latest.status == Status.PENDING and not matches:
        finish(latest, Outcome(Status.SUPERSEDED, "A versão pretendida mudou."))
    attempt = latest if matches and latest.status == Status.PENDING else Installation.objects.create(
        assignment_id=row.pk, device_id=row.device_id, device_name=str(row.device)[:100],
        artifact=artifact, channel=row.channel, simulated=simulated, start_on_boot=row.start_on_boot,
        payload_fingerprint=fingerprint, hardware_id=hardware_id,
    )
    if payload_error:
        finish(attempt, Outcome(Status.PENDING, payload_error))
        return
    if simulated:
        finish(attempt, Outcome(Status.SIMULATED, "Sem comunicação com dispositivos."))
        return

    confirmed = attempts.filter(status=Status.SUCCESS, hardware_id=hardware_id).select_related("artifact").first()
    previous = None if confirmed is None else PreviousScript(
        confirmed.remote_slot, confirmed.artifact.source, confirmed.payload_fingerprint,
    )

    def before_write():
        current = Assignment.objects.select_related("device__primary_ip4", "script__repository", "channel", "pinned_version").filter(
            pk=row.pk, enabled=True, channel__enabled=True, script__repository__enabled=True,
        ).first()
        if (current is None or current.device_id != row.device_id or current.script_id != row.script_id
                or current.channel_id != row.channel_id or current.start_on_boot != row.start_on_boot
                or current.parameters != row.parameters or current.credential_refs != row.credential_refs
                or hardware_for(current, lab) != hardware
                or target_for(current, promotion_only=promotion_only) != artifact):
            return False
        finish(attempt, Outcome(Status.RUNNING))
        return True

    slot_name = f"nbs-{row.script.slug}"
    if not row.script.repository.legacy:
        slot_name = f"nbs-{row.script.pk}-{row.script.slug[:20]}"
    outcome = install(
        hardware.client(), hardware_id, slot_name, source,
        row.start_on_boot, previous, before_write,
    )
    finish(attempt, outcome)


def synchronise(repository, config):
    try:
        if repository.legacy:
            repository.url = config["git_url"]
        sync(repository, config["git_cache"])
        repository.error = ""
    except (CatalogueError, OSError, UnicodeError) as exc:
        repository.error = str(exc)[:240]
    repository.checked = timezone.now()
    repository.save(update_fields=["checked", "error"])


@system_job(interval=5)
class ShellyReconciliation(JobRunner):
    class Meta:
        name = "Sincronizar e reconciliar scripts Shelly"

    def run(self, *args, force=False, **kwargs):
        config = plugin_settings()
        if not config["reconcile_enabled"]:
            return
        with main_lock() as acquired:
            if not acquired:
                self.logger.info("Já está a decorrer uma reconciliação Shelly.")
                return
            if not config.get("legacy_catalogue", False):
                from .application_jobs import reconcile_applications

                try:
                    reconcile_applications(config)
                except (OSError, KeyError, TypeError, ValueError):
                    self.logger.error("Shelly application reconciliation failed. Check the worker configuration.")
                    raise
                return
            for repository in Repository.objects.filter(enabled=True):
                if not force and repository.checked and timezone.now() < (
                    repository.checked + timedelta(minutes=repository.interval - 1)
                ):
                    continue
                synchronise(repository, config)
                if repository.error:
                    self.logger.warning("Falha ao sincronizar %s. A usar o catálogo importado.", repository.name)
                if repository.mapping_set.filter(enabled=True).exclude(error="").exists():
                    self.logger.warning("Há referências suspensas em %s.", repository.name)
            secret_directory = config.get("secret_directory", "")
            try:
                lab = None if config["simulate"] else LabTarget.load(config["lab_file"], secret_directory)
            except (OSError, KeyError, TypeError, ValueError):
                self.logger.error("A configuração de laboratório é inválida. Reconciliação suspensa.")
                return
            valid = set(Mapping.objects.filter(
                enabled=True, channel__enabled=True, repository__enabled=True, error="",
            ).values_list("repository_id", "channel_id"))
            reconcile(lab, valid, self.logger, secret_directory=secret_directory)
