"""Application catalogue, distribution policy and device state."""
from django.core.exceptions import ValidationError
from django.db import models
from django.utils.translation import gettext_lazy as _
from netbox.models import NetBoxModel


class Application(NetBoxModel):
    identifier = models.SlugField(max_length=80)
    title = models.CharField(max_length=150)
    description = models.TextField(blank=True)
    classification = models.JSONField(default=list, blank=True)
    documentation = models.CharField(max_length=500, blank=True)
    archived = models.BooleanField(default=False)
    legacy_script = models.OneToOneField("Script", null=True, blank=True, on_delete=models.PROTECT)

    class Meta:
        ordering = ("title", "pk")

    def __str__(self):
        return self.title


class Revision(models.Model):
    application = models.ForeignKey(Application, on_delete=models.PROTECT, related_name="revisions")
    number = models.PositiveIntegerField()
    version = models.CharField(max_length=100)
    digest = models.CharField(max_length=64)
    definition = models.JSONField()
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-number",)
        constraints = [
            models.UniqueConstraint(fields=("application", "number"), name="shelly_revision_number"),
            models.UniqueConstraint(fields=("application", "digest"), name="shelly_revision_digest"),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError(_("A revision is immutable."))
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.application} {self.version} (r{self.number})"


class ApplicationOrigin(models.Model):
    application = models.ForeignKey(Application, on_delete=models.PROTECT, related_name="origins")
    # Keep this internal model out of the native Data Source related-objects panel.
    source = models.ForeignKey("core.DataSource", on_delete=models.SET_NULL, null=True, related_name="+")
    source_name = models.CharField(max_length=100)
    synced_at = models.DateTimeField(null=True)
    error = models.CharField(max_length=240, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("source", "application"), name="shelly_application_origin")]

    def __str__(self):
        return self.source_name


class Observation(models.Model):
    origin = models.ForeignKey(ApplicationOrigin, on_delete=models.PROTECT, related_name="observations")
    revision = models.ForeignKey(Revision, on_delete=models.PROTECT)
    synced_at = models.DateTimeField()
    reference = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ("-synced_at", "-pk")
        constraints = [models.UniqueConstraint(fields=("origin", "synced_at"), name="shelly_observation_sync")]


class Membership(NetBoxModel):
    channel = models.ForeignKey("Channel", on_delete=models.PROTECT)
    device = models.ForeignKey("dcim.Device", on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("channel", "device"), name="shelly_channel_device")]

    def __str__(self):
        return f"{self.device} / {self.channel}"


class ChannelApplication(NetBoxModel):
    class Policy(models.TextChoices):
        MANUAL = "manual", _("Manual")
        FIXED = "fixed", _("Fixed")
        FOLLOW = "follow", _("Follow source")

    channel = models.ForeignKey("Channel", on_delete=models.PROTECT)
    application = models.ForeignKey(Application, on_delete=models.PROTECT)
    policy = models.CharField(max_length=8, choices=Policy, default=Policy.MANUAL)
    origin = models.ForeignKey(ApplicationOrigin, null=True, blank=True, on_delete=models.PROTECT)
    revision = models.ForeignKey(Revision, null=True, blank=True, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("channel", "application"), name="shelly_channel_application")]

    def clean(self):
        super().clean()
        if self.policy == self.Policy.FOLLOW and not self.origin_id:
            raise ValidationError({"origin": _("Select the source to follow.")})
        if self.origin_id and self.origin.application_id != self.application_id:
            raise ValidationError({"origin": _("The source belongs to another application.")})
        if self.revision_id and self.revision.application_id != self.application_id:
            raise ValidationError({"revision": _("The revision belongs to another application.")})

    def __str__(self):
        return f"{self.application} / {self.channel}"


class ApplicationPromotion(NetBoxModel):
    class State(models.TextChoices):
        PENDING = "pending", _("Pending")
        APPROVED = "approved", _("Approved")
        REJECTED = "rejected", _("Rejected")

    target = models.ForeignKey(ChannelApplication, on_delete=models.PROTECT, related_name="promotions")
    source_channel = models.ForeignKey("Channel", null=True, blank=True, on_delete=models.PROTECT)
    revision = models.ForeignKey(Revision, on_delete=models.PROTECT, related_name="+")
    previous = models.ForeignKey(Revision, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    actor = models.CharField(max_length=150)
    requester_id = models.PositiveBigIntegerField(null=True, editable=False)
    reason = models.TextField()
    state = models.CharField(max_length=8, choices=State)
    reviewer = models.CharField(max_length=150, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created", "-pk")
        permissions = [("review", "Can review an application promotion")]


class Deployment(NetBoxModel):
    class State(models.TextChoices):
        UNKNOWN = "unknown", _("Unknown")
        READY = "ready", _("Ready")
        ABSENT = "absent", _("Absent")
        INSTALLED = "installed", _("Installed")
        DRIFT = "drift", _("Drift detected")
        OFFLINE = "offline", _("Unreachable")
        CONFLICT = "conflict", _("Channel conflict")
        ORPHAN = "orphan", _("No channel authorizes this installation")
        BLOCKED = "blocked", _("Blocked")
        INTERVENTION = "intervention", _("Intervention required")

    device = models.ForeignKey("dcim.Device", on_delete=models.PROTECT)
    application = models.ForeignKey(Application, on_delete=models.PROTECT)
    desired = models.ForeignKey(Revision, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    installed = models.ForeignKey(Revision, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    state = models.CharField(max_length=13, choices=State, default=State.UNKNOWN)
    detail = models.CharField(max_length=240, blank=True)
    checked = models.DateTimeField(null=True, blank=True)
    hold = models.BooleanField(default=False)
    slots = models.JSONField(default=dict, blank=True)
    boot_overrides = models.JSONField(default=dict, blank=True, editable=False)
    parameters = models.JSONField(default=dict, blank=True)
    credential_refs = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ("device", "application")
        constraints = [models.UniqueConstraint(fields=("device", "application"), name="shelly_device_application")]
        permissions = [
            ("install", "Can install Shelly applications"),
            ("update", "Can update Shelly applications"),
            ("uninstall", "Can uninstall Shelly applications"),
            ("rollback", "Can roll back Shelly applications"),
            ("use_credentials", "Can configure Shelly credentials"),
        ]

    def __str__(self):
        return f"{self.device} / {self.application}"


class Operation(models.Model):
    class Action(models.TextChoices):
        INSTALL = "install", _("Install")
        UPDATE = "update", _("Update")
        UNINSTALL = "uninstall", _("Uninstall")
        ROLLBACK = "rollback", _("Rollback")

    class State(models.TextChoices):
        QUEUED = "queued", _("Queued")
        RUNNING = "running", _("Running")
        SIMULATED = "simulated", _("Simulated")
        COMPLETE = "complete", _("Complete")
        BLOCKED = "blocked", _("Blocked")
        RESTORED = "restored", _("Previous state restored")
        FAILED = "failed", _("Intervention required")

    deployment = models.ForeignKey(Deployment, on_delete=models.PROTECT, related_name="operations")
    revision = models.ForeignKey(Revision, null=True, on_delete=models.PROTECT)
    action = models.CharField(max_length=9, choices=Action)
    state = models.CharField(max_length=9, choices=State, default=State.QUEUED)
    actor = models.CharField(max_length=150)
    simulated = models.BooleanField(default=True)
    fingerprint = models.CharField(max_length=64, blank=True)
    detail = models.CharField(max_length=240, blank=True)
    components = models.JSONField(default=list, blank=True)
    created = models.DateTimeField(auto_now_add=True)
    finished = models.DateTimeField(null=True)

    class Meta:
        ordering = ("-pk",)
        constraints = [models.UniqueConstraint(fields=("deployment",),
            condition=models.Q(state__in=("queued", "running")), name="shelly_single_active_operation")]
