from urllib.parse import urlsplit

from django import forms
from django.db.models import Q

from dcim.models import Device

from .models import (
    LEGACY_CHANNEL_IDS, SHELLY_MANUFACTURER, Assignment, Channel, Mapping, Policy, Repository, Script, ScriptVersion,
)
from .parameters import ParameterError, validate_parameters


class SettingsForm(forms.Form):
    channel = forms.ModelChoiceField(label="Canal", queryset=Channel.objects.order_by("name"))
    policy = forms.ChoiceField(label="Política de actualização", choices=[
        ("", "Predefinição do canal"), *Policy.choices,
    ], required=False)
    pinned_version = forms.ModelChoiceField(
        label="Versão fixa", queryset=ScriptVersion.objects.select_related("script__repository", "channel"), required=False,
    )
    enabled = forms.BooleanField(label="Gerir esta associação", required=False, initial=True)
    start_on_boot = forms.BooleanField(label="Arrancar quando o Shelly liga", required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field.widget, forms.Select):
                field.widget.attrs["class"] = "form-select"

    def clean(self):
        cleaned = super().clean()
        channel = cleaned.get("channel")
        policy = cleaned.get("policy") or (channel.policy if channel else Policy.AUTO)
        cleaned["policy"] = policy
        version = cleaned.get("pinned_version")
        if policy == Policy.PIN and not version:
            self.add_error("pinned_version", "Selecciona uma versão.")
        if policy == Policy.AUTO and version:
            self.add_error("pinned_version", "Limpa a versão fixa para activar a política automática.")
        if version and version.channel != channel:
            self.add_error("pinned_version", "Selecciona uma versão do canal escolhido.")
        return cleaned

    def apply_to(self, assignment):
        for key in ("channel", "policy", "pinned_version", "enabled", "start_on_boot", "parameters", "credential_refs"):
            if key in self.cleaned_data:
                setattr(assignment, key, self.cleaned_data[key])



class DistributionForm(SettingsForm):
    enabled = None
    start_on_boot = None


class AssignmentForm(SettingsForm):
    parameters = forms.JSONField(
        label="Parâmetros públicos", required=False,
        help_text="Objecto JSON disponível no script através de SHELLY_PARAMS.",
        widget=forms.Textarea(attrs={"class": "form-control font-monospace", "rows": 3}),
    )
    credential_refs = forms.JSONField(
        label="Referências de credenciais", required=False,
        help_text="Objecto JSON que associa nomes de parâmetros a ficheiros de credenciais no worker.",
        widget=forms.Textarea(attrs={"class": "form-control font-monospace", "rows": 3}),
    )
    device = forms.ModelChoiceField(label="Dispositivo", queryset=Device.objects.none())
    script = forms.ModelChoiceField(label="Script", queryset=Script.objects.select_related("repository").order_by("slug"))

    def __init__(self, *args, devices, assignment=None, allow_credentials=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["device"].queryset = devices
        self.order_fields(["device", "script", *SettingsForm.base_fields])
        self.assignment = assignment
        if not allow_credentials:
            self.fields.pop("credential_refs")
        if assignment:
            self.fields["device"].disabled = True
            self.fields["script"].disabled = True
        else:
            self.fields["device"].queryset = devices.filter(device_type__manufacturer__name__iexact=SHELLY_MANUFACTURER)
            self.fields["channel"].queryset = self.fields["channel"].queryset.exclude(pk__in=LEGACY_CHANNEL_IDS)

    def clean(self):
        cleaned = super().clean()
        cleaned["parameters"] = {} if cleaned.get("parameters") is None else cleaned["parameters"]
        references = cleaned.get("credential_refs")
        if references is None:
            references = {}
        if "credential_refs" in self.fields:
            cleaned["credential_refs"] = references
        try:
            validate_parameters(cleaned["parameters"], references)
        except ParameterError as exc:
            self.add_error(None, str(exc))
        version, script = cleaned.get("pinned_version"), cleaned.get("script")
        device = cleaned.get("device")
        if version and version.script != script:
            self.add_error("pinned_version", "Selecciona uma versão do script escolhido.")
        if not self.assignment and device and script:
            if Assignment.objects.filter(device=device, script=script).exists():
                self.add_error("script", "Este dispositivo já tem uma associação para o script.")
        return cleaned


class RepositoryForm(forms.ModelForm):
    class Meta:
        model = Repository
        fields = ("name", "url", "enabled", "interval", "manifest", "include", "exclude")
        widgets = {"include": forms.Textarea(attrs={"rows": 3}), "exclude": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields["url"].disabled = True
            self.fields["manifest"].disabled = True

    def clean_url(self):
        value = self.cleaned_data["url"]
        if self.instance.pk:
            return value
        parsed = urlsplit(value)
        if (parsed.scheme not in ("https", "ssh") or not parsed.hostname or parsed.password is not None
                or parsed.query or parsed.fragment or (parsed.scheme == "https" and parsed.username)
                or any(c.isspace() for c in value)):
            raise forms.ValidationError("Usa https:// ou ssh:// sem credenciais incorporadas.")
        return value

    def clean_interval(self):
        value = self.cleaned_data["interval"]
        if value % 5 or value > 525600:
            raise forms.ValidationError("Escolhe um múltiplo de cinco minutos até um ano.")
        return value


class ChannelForm(forms.ModelForm):
    class Meta:
        model = Channel
        fields = ("name", "enabled", "policy", "confirmation", "approval", "simulate")


class MappingForm(forms.ModelForm):
    class Meta:
        model = Mapping
        fields = ("repository", "channel", "kind", "ref", "releases", "enabled")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields["repository"].disabled = True
            self.fields["channel"].disabled = True


class PromotionForm(forms.Form):
    channel = forms.ModelChoiceField(
        label="Canal de destino", queryset=Channel.objects.none(),
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def __init__(self, *args, artifact, destination=None, **kwargs):
        super().__init__(*args, **kwargs)
        mappings = Mapping.objects.filter(repository_id=artifact.script.repository_id)
        blocked = mappings.filter(Q(enabled=False) | ~Q(error="")).values("channel_id")
        self.fields["channel"].queryset = Channel.objects.filter(enabled=True).exclude(
            pk__in=blocked,
        ).order_by("name")
        if destination:
            self.initial["channel"] = destination
            self.fields["channel"].disabled = True
