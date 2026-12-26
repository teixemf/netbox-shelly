from django import forms

from dcim.models import Device

from .models import Assignment, Channel, Policy, Script, ScriptVersion


class SettingsForm(forms.Form):
    channel = forms.ChoiceField(label="Canal", choices=Channel.choices)
    policy = forms.ChoiceField(label="Política de actualização", choices=[
        ("", "Predefinição do canal"), *Policy.choices,
    ], required=False)
    pinned_version = forms.ModelChoiceField(
        label="Versão fixa", queryset=ScriptVersion.objects.select_related("script"), required=False,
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
        policy = cleaned.get("policy") or (Policy.PIN if channel == Channel.PRD else Policy.AUTO)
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
        for key in ("channel", "policy", "pinned_version", "enabled", "start_on_boot"):
            if key in self.cleaned_data:
                setattr(assignment, key, self.cleaned_data[key])



class DistributionForm(SettingsForm):
    enabled = None
    start_on_boot = None


class AssignmentForm(SettingsForm):
    device = forms.ModelChoiceField(label="Dispositivo", queryset=Device.objects.none())
    script = forms.ModelChoiceField(label="Script", queryset=Script.objects.order_by("slug"))

    def __init__(self, *args, devices, assignment=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["device"].queryset = devices
        self.order_fields(["device", "script", *SettingsForm.base_fields])
        self.assignment = assignment
        if assignment:
            self.fields["device"].disabled = True
            self.fields["script"].disabled = True

    def clean(self):
        cleaned = super().clean()
        version, script = cleaned.get("pinned_version"), cleaned.get("script")
        device = cleaned.get("device")
        if version and version.script != script:
            self.add_error("pinned_version", "Selecciona uma versão do script escolhido.")
        if not self.assignment and device and script:
            if Assignment.objects.filter(device=device, script=script).exists():
                self.add_error("script", "Este dispositivo já tem uma associação para o script.")
        return cleaned
