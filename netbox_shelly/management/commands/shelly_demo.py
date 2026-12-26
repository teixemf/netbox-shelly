from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from dcim.models import Device, DeviceRole, DeviceType, Manufacturer, Site

from ...jobs import main_lock, plugin_settings, reconcile
from ...catalogue import sync
from ...models import Assignment, Channel, Policy, ScriptVersion


class Command(BaseCommand):
    help = "Carrega dados fictícios e simula as instalações iniciais."

    def handle(self, *args, **options):
        with main_lock() as acquired:
            if not acquired:
                raise CommandError("Já decorre uma reconciliação.")
            self.seed()

    @transaction.atomic
    def seed(self):
        config = plugin_settings()
        if config["lab_file"]:
            raise CommandError("Desactiva o laboratório real antes de carregar os dados fictícios.")
        errors = sync(config["git_url"], config["git_cache"])
        if errors:
            raise CommandError(" ".join(errors))
        version = ScriptVersion.objects.get(script__slug="ha_watchdog", channel=Channel.PRD, version="1.0.0")
        site, _ = Site.objects.get_or_create(name="Shelly Demo", defaults={"slug": "shelly-demo"})
        manufacturer, _ = Manufacturer.objects.get_or_create(name="Shelly Demo", defaults={"slug": "shelly-demo"})
        device_type, _ = DeviceType.objects.get_or_create(
            manufacturer=manufacturer, model="Shelly Demo", defaults={"slug": "shelly-demo"},
        )
        role, _ = DeviceRole.objects.get_or_create(name="Shelly Demo", defaults={"slug": "shelly-demo"})
        for number in range(1, 6):
            device, _ = Device.objects.get_or_create(
                name=f"shelly-demo-{number:02}", site=site, defaults={"device_type": device_type, "role": role},
            )
            Assignment.objects.get_or_create(device=device, script=version.script, defaults={
                "channel": Channel.PRD, "policy": Policy.PIN, "pinned_version": version,
            })
        reconcile(None)
        self.stdout.write(self.style.SUCCESS("Cinco Shelly fictícios prontos para a demonstração."))
