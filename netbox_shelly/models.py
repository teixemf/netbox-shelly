from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models
from django.urls import reverse
from netbox.models import NetBoxModel


class Channel(models.TextChoices):
    DEV = "dev", "DEV"
    TST = "tst", "TST"
    PRD = "prd", "PRD"


class Policy(models.TextChoices):
    AUTO = "auto", "Automática"
    PIN = "pin", "Versão fixa"


class Script(models.Model):
    slug = models.SlugField(unique=True, max_length=40, validators=[
        RegexValidator(r"^[a-z0-9][a-z0-9_-]*\Z"),
    ])

    def __str__(self):
        return self.slug


class ScriptVersion(models.Model):
    script = models.ForeignKey(Script, on_delete=models.PROTECT)
    channel = models.CharField(max_length=3, choices=Channel)
    version = models.CharField(max_length=100)
    commit = models.CharField(max_length=64)
    digest = models.CharField(max_length=64)
    source = models.TextField()
    current = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("script", "channel", "version"), name="shelly_version_key"),
            models.UniqueConstraint(fields=("script", "channel"), condition=models.Q(current=True),
                                    name="shelly_current_version"),
        ]

    def __str__(self):
        return f"{self.script} · {self.get_channel_display()} · {self.version}"


class Assignment(NetBoxModel):
    device = models.ForeignKey("dcim.Device", on_delete=models.CASCADE)
    script = models.ForeignKey(Script, on_delete=models.PROTECT)
    channel = models.CharField(max_length=3, choices=Channel)
    policy = models.CharField(max_length=4, choices=Policy)
    pinned_version = models.ForeignKey(ScriptVersion, on_delete=models.PROTECT, blank=True, null=True)
    enabled = models.BooleanField(default=True)
    start_on_boot = models.BooleanField(default=False)

    class Meta:
        ordering = ("device", "script")
        constraints = [
            models.UniqueConstraint(fields=("device", "script"), name="shelly_device_script"),
        ]

    def clean(self):
        if self.policy == Policy.PIN:
            if not self.pinned_version_id:
                raise ValidationError({"pinned_version": "Selecciona uma versão."})
            if (self.pinned_version.script_id != self.script_id
                    or self.pinned_version.channel != self.channel):
                raise ValidationError({"pinned_version": "A versão deve pertencer ao script e ao canal."})
        elif self.pinned_version_id:
            raise ValidationError({"pinned_version": "Limpa a versão fixa para activar a política automática."})

    def get_absolute_url(self):
        return reverse("plugins:netbox_shelly:assignment_edit", args=[self.pk])

    def __str__(self):
        return f"{self.device} / {self.script}"


class Status(models.TextChoices):
    PENDING = "pending", "Pendente"
    RUNNING = "running", "Em execução"
    SUCCESS = "success", "Confirmada"
    SIMULATED = "simulated", "Simulada"
    BLOCKED = "blocked", "Bloqueada"
    RESTORED = "restored", "Versão anterior restaurada"
    FAILED = "failed", "Requer intervenção"
    SUPERSEDED = "superseded", "Substituída"


class Installation(models.Model):
    # Identificadores da main. Estas linhas nunca acompanham uma branch.
    assignment_id = models.PositiveBigIntegerField(db_index=True)
    device_id = models.PositiveBigIntegerField(db_index=True)
    device_name = models.CharField(max_length=100)
    artifact = models.ForeignKey(ScriptVersion, on_delete=models.PROTECT)
    simulated = models.BooleanField()
    start_on_boot = models.BooleanField()
    status = models.CharField(max_length=12, choices=Status, default=Status.PENDING)
    detail = models.CharField(max_length=240, blank=True)
    remote_slot = models.PositiveIntegerField(blank=True, null=True)
    hardware_id = models.CharField(max_length=80, blank=True)
    resumed_at = models.DateTimeField(blank=True, null=True)
    resumed_by = models.CharField(max_length=150, blank=True)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-pk",)
        indexes = [models.Index(fields=("assignment_id", "simulated", "-id"),
                                name="shelly_install_latest")]
