from contextlib import contextmanager
import ipaddress

from django.conf import settings
from django.db import DEFAULT_DB_ALIAS, connection, router
from netbox.jobs import JobRunner, system_job

from .catalogue import CatalogueError, sync, target_for
from .engine import LabTarget, Outcome, PreviousScript, install
from .models import Assignment, Channel, Installation, Status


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
    if not lab or row.channel not in (Channel.DEV, Channel.TST) or row.script.slug not in lab.scripts:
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


def reconcile(lab, logger=None):
    # Se um worker terminou a meio de uma escrita, a próxima execução deixa-a para revisão.
    for attempt in Installation.objects.filter(status=Status.RUNNING):
        finish(attempt, Outcome(Status.FAILED, "A execução foi interrompida. Verifica o equipamento."))
    assignments = Assignment.objects.filter(enabled=True).select_related(
        "device__primary_ip4", "script", "pinned_version",
    )
    for row in assignments.iterator():
        reconcile_one(row, lab)
    if logger:
        logger.info("Reconciliação Shelly concluída.")


def reconcile_one(row, lab):
    artifact = target_for(row)
    if artifact is None:
        return
    hardware = hardware_for(row, lab)
    simulated = hardware is None
    attempts = Installation.objects.filter(assignment_id=row.pk, simulated=simulated)
    hardware_id = "" if simulated else hardware.hardware_id

    # As suspensões de uma escrita real aplicam-se à associação enquanto não forem resolvidas.
    if attempts.filter(status__in=(Status.RESTORED, Status.FAILED), resumed_at__isnull=True).exists():
        return

    latest = attempts.first()
    matches = (
        latest and latest.artifact_id == artifact.pk and latest.start_on_boot == row.start_on_boot
        and latest.hardware_id == hardware_id and not latest.resumed_at
    )
    if matches and latest.status in (Status.SUCCESS, Status.SIMULATED, Status.BLOCKED):
        return
    if latest and latest.status == Status.PENDING and not matches:
        finish(latest, Outcome(Status.SUPERSEDED, "A versão pretendida mudou."))
    attempt = latest if matches and latest.status == Status.PENDING else Installation.objects.create(
        assignment_id=row.pk, device_id=row.device_id, device_name=str(row.device)[:100],
        artifact=artifact, simulated=simulated, start_on_boot=row.start_on_boot, hardware_id=hardware_id,
    )
    if simulated:
        finish(attempt, Outcome(Status.SIMULATED, "Sem comunicação com dispositivos."))
        return

    confirmed = attempts.filter(status=Status.SUCCESS, hardware_id=hardware_id).select_related("artifact").first()
    previous = None if confirmed is None else PreviousScript(
        confirmed.remote_slot, confirmed.artifact.source,
    )

    def before_write():
        current = Assignment.objects.select_related("device__primary_ip4", "script", "pinned_version").filter(
            pk=row.pk, enabled=True,
        ).first()
        if (current is None or current.device_id != row.device_id or current.script_id != row.script_id
                or current.start_on_boot != row.start_on_boot or hardware_for(current, lab) != hardware
                or target_for(current) != artifact):
            return False
        finish(attempt, Outcome(Status.RUNNING))
        return True

    outcome = install(
        hardware.client(), hardware_id, f"nbs-{row.script.slug}", artifact.source,
        row.start_on_boot, previous, before_write,
    )
    finish(attempt, outcome)


@system_job(interval=5)
class ShellyReconciliation(JobRunner):
    class Meta:
        name = "Sincronizar e reconciliar scripts Shelly"

    def run(self, *args, **kwargs):
        config = plugin_settings()
        if not config["reconcile_enabled"]:
            return
        with main_lock() as acquired:
            if not acquired:
                self.logger.info("Já está a decorrer uma reconciliação Shelly.")
                return
            if config["git_url"]:
                try:
                    for error in sync(config["git_url"], config["git_cache"]):
                        self.logger.warning(error)
                except (CatalogueError, OSError):
                    self.logger.warning("O Git está indisponível. Mantém-se o último catálogo válido.")
            try:
                lab = LabTarget.load(config["lab_file"])
            except (OSError, KeyError, TypeError, ValueError):
                self.logger.error("A configuração de laboratório é inválida. Reconciliação suspensa.")
                return
            reconcile(lab, self.logger)
