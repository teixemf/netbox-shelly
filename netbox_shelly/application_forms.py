from django import forms
from django.utils.translation import gettext_lazy as _

from .application_models import Application, ChannelApplication, Deployment, Revision
from .models import Channel
from .parameters import ParameterError, validate_parameters


class ChannelForm(forms.ModelForm):
    class Meta:
        model = Channel
        fields = ("name", "description", "enabled", "confirmation", "approval", "simulate", "require_simulation",
                  "auto_install", "auto_update", "auto_uninstall")
        labels = {
            "name": _("Name"), "description": _("Description"), "enabled": _("Enabled"),
            "confirmation": _("Require confirmation"), "approval": _("Require a second operator"),
            "simulate": _("Always simulate"), "require_simulation": _("Simulate before applying"),
            "auto_install": _("Automatically install"), "auto_update": _("Automatically update"),
            "auto_uninstall": _("Allow explicit uninstallation"),
        }


class ChannelApplicationForm(forms.ModelForm):
    class Meta:
        model = ChannelApplication
        fields = ("application", "policy", "origin")
        labels = {"application": _("Application"), "policy": _("Policy"), "origin": _("Source")}

    def __init__(self, *args, user, channel, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.channel = channel
        self.fields["application"].queryset = Application.objects.restrict(user, "view").filter(archived=False)
        self.fields["origin"].queryset = self.fields["origin"].queryset.filter(
            application__in=self.fields["application"].queryset,
        ).select_related("source")
        if self.instance.pk:
            self.fields["application"].disabled = True


class PromotionBatchForm(forms.Form):
    target = forms.ModelChoiceField(label=_("Destination channel"), queryset=Channel.objects.filter(enabled=True))
    source = forms.ModelChoiceField(label=_("Source channel"), queryset=Channel.objects.all(), required=False)
    revisions = forms.ModelMultipleChoiceField(label=_("Revisions"), queryset=Revision.objects.none())
    reason = forms.CharField(label=_("Reason"), max_length=1000, widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["revisions"].queryset = Revision.objects.filter(
            application__in=Application.objects.restrict(user, "view").filter(archived=False),
        ).select_related("application").order_by("application__title", "-number")

    def clean_revisions(self):
        revisions = self.cleaned_data["revisions"]
        if len({revision.application_id for revision in revisions}) != len(revisions):
            raise forms.ValidationError(_("Select one revision per application."))
        return revisions


class DeploymentForm(forms.ModelForm):
    class Meta:
        model = Deployment
        fields = ("parameters", "credential_refs", "hold")
        labels = {"parameters": _("Public parameters"), "credential_refs": _("Credential references"),
                  "hold": _("Hold automatic changes")}

    def clean(self):
        cleaned = super().clean()
        if not self.errors:
            cleaned["parameters"] = cleaned["parameters"] if cleaned["parameters"] is not None else {}
            cleaned["credential_refs"] = cleaned["credential_refs"] if cleaned["credential_refs"] is not None else {}
            try:
                validate_parameters(cleaned["parameters"], cleaned["credential_refs"])
            except ParameterError as exc:
                raise forms.ValidationError(str(exc)) from None
        return cleaned
