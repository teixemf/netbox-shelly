from django.core.management.base import BaseCommand, CommandError

from ...jobs import ShellyReconciliation, main_lock, plugin_settings


class Command(BaseCommand):
    help = "Coloca uma reconciliação Shelly imediata na fila do NetBox."

    def handle(self, *args, **options):
        if not plugin_settings()["reconcile_enabled"]:
            raise CommandError("A reconciliação Shelly está suspensa.")
        with main_lock() as acquired:
            if not acquired:
                raise CommandError("Já decorre uma reconciliação.")
            job = ShellyReconciliation.enqueue(force=True)
        self.stdout.write(self.style.SUCCESS(f"Job {job.pk} colocado na fila."))
