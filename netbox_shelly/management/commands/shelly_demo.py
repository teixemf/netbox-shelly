from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.models import DataSource
from dcim.models import Device, DeviceRole, DeviceType, Manufacturer, Site

from ...application_jobs import reconcile_applications
from ...application_models import ApplicationOrigin, ChannelApplication, Membership
from ...application_sources import import_applications
from ...jobs import main_lock, plugin_settings
from ...models import SHELLY_MANUFACTURER, Channel


class Command(BaseCommand):
    help = "Load fictitious Shelly devices and run an application simulation."

    def add_arguments(self, parser):
        parser.add_argument("--source", default="/development/applications-demo-repo")

    def handle(self, *args, **options):
        with main_lock() as acquired:
            if not acquired:
                raise CommandError("Reconciliation is in progress.")
            if plugin_settings()["lab_file"]:
                raise CommandError("Disable laboratory mode before seeding the demonstration.")
            with transaction.atomic():
                self.seed(options["source"])
            self.stdout.write(self.style.SUCCESS("Shelly application demonstration ready."))

    def seed(self, path):
        source, _ = DataSource.objects.get_or_create(name="Shelly 0.6 Demo", defaults={
            "type": "git", "source_url": path, "parameters": {},
        })
        source.sync()
        import_applications(source.pk, ["energy-monitor", "watchdog"])
        channel, _ = Channel.objects.get_or_create(name="Shelly 0.6 Demo", defaults={
            "simulate": True, "auto_install": True, "auto_update": True, "confirmation": False,
        })
        for origin in ApplicationOrigin.objects.filter(source=source):
            ChannelApplication.objects.get_or_create(channel=channel, application=origin.application, defaults={
                "policy": ChannelApplication.Policy.FOLLOW, "origin": origin,
            })
        site, _ = Site.objects.get_or_create(name="Shelly 0.6 Demo", defaults={"slug": "shelly-06-demo"})
        manufacturer = Manufacturer.objects.filter(name__iexact=SHELLY_MANUFACTURER).first()
        if manufacturer is None:
            manufacturer = Manufacturer.objects.create(name=SHELLY_MANUFACTURER, slug="shelly")
        device_type, _ = DeviceType.objects.get_or_create(manufacturer=manufacturer, model="Shelly 0.6 Demo", defaults={
            "slug": "shelly-06-demo",
        })
        role, _ = DeviceRole.objects.get_or_create(name="Shelly 0.6 Demo", defaults={"slug": "shelly-06-demo"})
        for number in range(1, 6):
            device, _ = Device.objects.get_or_create(name=f"shelly-06-demo-{number:02}", site=site, defaults={
                "device_type": device_type, "role": role,
            })
            Membership.objects.get_or_create(device=device, channel=channel)
        reconcile_applications({**plugin_settings(), "simulate": True})
