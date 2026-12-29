from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, RegexValidator
from django.db import DEFAULT_DB_ALIAS, models
from django.db.models.signals import pre_save
from django.dispatch import receiver
from django.urls import reverse
from django.utils import timezone
from netbox.models import NetBoxModel
from utilities.serialization import deserialize_object

from .parameters import ParameterError, validate_parameters


SHELLY_MANUFACTURER = "Shelly"
LEGACY_CHANNEL_IDS = ("dev", "tst", "prd")

def channel_key():
    return uuid4().hex


class Policy(models.TextChoices):
    AUTO = "auto", "Automática"
    PIN = "pin", "Versão fixa"


class Channel(models.Model):
    id = models.CharField(primary_key=True, max_length=32, default=channel_key, editable=False)
    name = models.CharField("Nome", unique=True, max_length=100)
    description = models.TextField(blank=True)
    auto_install = models.BooleanField(default=False)
    auto_update = models.BooleanField(default=False)
    auto_uninstall = models.BooleanField(default=False)
    require_simulation = models.BooleanField(default=False)
    policy = models.CharField("Política inicial", choices=Policy, default=Policy.AUTO, max_length=4)
    confirmation = models.BooleanField("Exigir confirmação na main", default=True)
    approval = models.BooleanField("Exigir aprovação por outra pessoa", default=False)
    simulate = models.BooleanField("Simular sempre", default=True)
    enabled = models.BooleanField("Activo", default=True)

    def __str__(self):
        return self.name


class Repository(models.Model):
    name = models.CharField("Nome", unique=True, max_length=100)
    url = models.CharField("URL Git", max_length=500)
    enabled = models.BooleanField("Activo", default=True)
    interval = models.PositiveIntegerField("Intervalo em minutos", default=5, validators=[MinValueValidator(5)])
    manifest = models.BooleanField("Usar shelly.json", default=False)
    include = models.TextField("Incluir caminhos (um padrão por linha)", default="**/*.js")
    exclude = models.TextField("Excluir caminhos", blank=True, default="**/node_modules/**\n**/tests/**")
    checked = models.DateTimeField(null=True, editable=False)
    error = models.CharField(max_length=240, blank=True, editable=False)
    legacy = models.BooleanField(default=False, editable=False)

    def __str__(self):
        return self.name


class Mapping(models.Model):
    class Kind(models.TextChoices):
        DEFAULT = "default", "Branch principal"
        BRANCH = "branch", "Branch"
        TAG = "tag", "Tag"
        COMMIT = "commit", "Commit completo"

    repository = models.ForeignKey(Repository, verbose_name="Repositório", on_delete=models.PROTECT)
    channel = models.ForeignKey(Channel, verbose_name="Canal", on_delete=models.PROTECT)
    kind = models.CharField("Tipo de referência", max_length=12, choices=Kind, default=Kind.DEFAULT)
    ref = models.CharField("Referência", max_length=255, blank=True)
    releases = models.BooleanField("Exigir versões SemVer no manifesto", default=False)
    enabled = models.BooleanField("Activo", default=True)
    error = models.CharField(max_length=240, blank=True, editable=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("repository", "channel"), name="shelly_mapping_key")]

    def clean(self):
        if (self.kind == self.Kind.DEFAULT) != (not self.ref):
            raise ValidationError({"ref": "Indica a referência apenas para branch, tag ou commit."})
        if self.kind == self.Kind.COMMIT:
            RegexValidator(r"^[0-9a-f]{40}\Z")(self.ref)
        if self.releases and self.repository_id and not self.repository.manifest:
            raise ValidationError("As versões SemVer exigem um manifesto.")

    def __str__(self):
        return f"{self.repository} · {self.channel}"


class Script(models.Model):
    repository = models.ForeignKey(Repository, on_delete=models.PROTECT)
    path = models.CharField(max_length=500, blank=True)
    slug = models.SlugField(max_length=40, validators=[
        RegexValidator(r"^[a-z0-9][a-z0-9_-]*\Z"),
    ])

    def __str__(self):
        return f"{self.repository} · {self.path or self.slug}"

    class Meta:
        constraints = [models.UniqueConstraint(fields=("repository", "slug"), name="shelly_script_key")]


class ScriptVersion(models.Model):
    script = models.ForeignKey(Script, on_delete=models.PROTECT)
    channel = models.ForeignKey(Channel, on_delete=models.PROTECT)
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
        return f"{self.script} · {self.channel} · {self.version}"


class Assignment(NetBoxModel):
    device = models.ForeignKey("dcim.Device", on_delete=models.CASCADE)
    script = models.ForeignKey(Script, on_delete=models.PROTECT)
    channel = models.ForeignKey(Channel, on_delete=models.PROTECT)
    policy = models.CharField(max_length=4, choices=Policy)
    pinned_version = models.ForeignKey(ScriptVersion, on_delete=models.PROTECT, blank=True, null=True)
    parameters = models.JSONField(default=dict, blank=True)
    credential_refs = models.JSONField(default=dict, blank=True)
    enabled = models.BooleanField(default=True)
    start_on_boot = models.BooleanField(default=False)

    class Meta:
        permissions = [("use_credentials", "Pode configurar referências de credenciais Shelly")]
        ordering = ("device", "script")
        constraints = [
            models.UniqueConstraint(fields=("device", "script"), name="shelly_device_script"),
        ]

    def clean(self):
        try:
            validate_parameters(self.parameters, self.credential_refs)
        except ParameterError as exc:
            raise ValidationError(str(exc)) from None
        if self.script_id and self.channel_id and not Mapping.objects.filter(
            repository_id=self.script.repository_id, channel_id=self.channel_id,
        ).exists():
            if self.policy != Policy.AUTO or not Promotion.objects.filter(
                script_id=self.script_id, channel_id=self.channel_id, review=Promotion.Review.APPROVED,
            ).exists():
                raise ValidationError("O repositório não disponibiliza este canal.")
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
    channel = models.ForeignKey(Channel, on_delete=models.PROTECT, null=True, blank=True)
    payload_fingerprint = models.CharField(max_length=64, blank=True, editable=False)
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


class Promotion(NetBoxModel):
    class Action(models.TextChoices):
        PROMOTE = "promote", "Promoção"
        RESTORE = "restore", "Reposição"

    class Review(models.TextChoices):
        PENDING = "pending", "Aguarda aprovação"
        APPROVED = "approved", "Aprovada"
        REJECTED = "rejected", "Rejeitada"

    script = models.ForeignKey(Script, on_delete=models.PROTECT)
    channel = models.ForeignKey(Channel, on_delete=models.PROTECT)
    artifact = models.ForeignKey(ScriptVersion, on_delete=models.PROTECT)
    previous = models.ForeignKey(
        ScriptVersion, on_delete=models.PROTECT, null=True, blank=True, related_name="+",
    )
    action = models.CharField(max_length=7, choices=Action)
    actor = models.CharField(max_length=150)
    requester_id = models.PositiveBigIntegerField(null=True, editable=False)
    review = models.CharField(max_length=8, choices=Review, default=Review.APPROVED)
    reviewer = models.CharField(max_length=150, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        # A última promoção aplicada na main prevalece.
        ordering = ("-last_updated", "-pk")
        indexes = [models.Index(fields=("script", "channel", "-last_updated", "-id"),
                                name="shelly_promotion_latest")]

    @classmethod
    def deserialize_object(cls, data, pk=None):
        instance = deserialize_object(cls, data, pk=pk)
        instance.object._branch_replay = True
        return instance

    def clean(self):
        super().clean()
        if self.artifact_id and self.artifact.script_id != self.script_id:
            raise ValidationError({"artifact": "A versão deve pertencer ao script."})
        if self.previous_id and self.previous.script_id != self.script_id:
            raise ValidationError({"previous": "A versão anterior deve pertencer ao script."})

    def __str__(self):
        return f"{self.script} · {self.channel} · {self.artifact.version}"


@receiver(pre_save, sender=Promotion)
def timestamp_promotion_merge(sender, instance, raw, using, **kwargs):
    # As primeiras versões do Branching copiavam last_updated da branch durante o merge.
    if raw and using == DEFAULT_DB_ALIAS and getattr(instance, "_branch_replay", False):
        instance.last_updated = timezone.now()


# Django discovers the application models through this module.
from . import application_models  # noqa: E402,F401
