from contextlib import nullcontext

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.core.signing import Signer
from django.db import IntegrityError, router, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST, require_http_methods

from dcim.models import Device
from netbox.views.generic import ObjectView
from utilities.views import ViewTab, register_model_view

from .catalogue import channel_version, target_for
from .forms import AssignmentForm, ChannelForm, DistributionForm, MappingForm, PromotionForm, RepositoryForm
from .jobs import main_lock, plugin_settings
from .models import (
    SHELLY_MANUFACTURER, Assignment, Channel, Installation, Mapping, Promotion, Repository, Script, ScriptVersion, Status,
)


PROMOTION_HISTORY_URL = "plugins:netbox_shelly:promotions"
ADD_PROMOTION = "netbox_shelly.add_promotion"
REVIEW_PROMOTION = "netbox_shelly.change_promotion"
VIEW_PROMOTION = "netbox_shelly.view_promotion"
VIEW_SCRIPT = "netbox_shelly.view_script"

LIST_URL = "plugins:netbox_shelly:assignment_list"
USE_CREDENTIALS = "netbox_shelly.use_credentials_assignment"
VIEW_ASSIGNMENT = "netbox_shelly.view_assignment"
VIEW_HISTORY = "netbox_shelly.view_installation"

try:
    from netbox_branching.contextvars import active_branch
except ImportError:
    active_branch = None


def in_branch():
    return active_branch is not None and active_branch.get() is not None


def legacy_write_allowed():
    return plugin_settings().get("legacy_catalogue", False)


def require_legacy_write():
    if not legacy_write_allowed():
        raise PermissionDenied


def assignments_for(request, action="view"):
    devices = Device.objects.restrict(request.user, "view").values("pk")
    return Assignment.objects.restrict(request.user, action).filter(device_id__in=devices).select_related(
        "device", "script__repository", "channel", "pinned_version",
    )


def filter_value(data, key):
    value = data.get(key, "")
    if key == "script":
        return value if value.isascii() and value.isdecimal() and len(value) < 19 else ""
    return value if Channel.objects.filter(pk=value).exists() else ""


def filtered_assignments(queryset, script, channel):
    if script:
        queryset = queryset.filter(script_id=script)
    if channel:
        queryset = queryset.filter(channel=channel)
    return queryset


def assignment_context(request, queryset):
    page = Paginator(queryset, 50).get_page(request.GET.get("page"))
    rows = []
    can_view_history = request.user.has_perm(VIEW_HISTORY)
    for assignment in page.object_list:
        observed = Installation.objects.none()
        if can_view_history:
            # Um objecto criado só na branch pode ter um ID que ainda não é válido na main.
            observed = Installation.objects.filter(
                assignment_id=assignment.pk, device_id=assignment.device_id,
                artifact__script_id=assignment.script_id,
            ).select_related("artifact")
        rows.append({
            "assignment": assignment,
            "target": target_for(assignment),
            "latest": observed.first(),
            "confirmed": observed.filter(status=Status.SUCCESS).first(),
            "simulated": observed.filter(status=Status.SIMULATED).first(),
        })
    return {"rows": rows, "page_obj": page, "in_branch": in_branch(), "legacy_write": legacy_write_allowed()}


@login_required
@permission_required(VIEW_ASSIGNMENT, raise_exception=True)
def assignment_list(request):
    script = filter_value(request.GET, "script")
    channel = filter_value(request.GET, "channel")
    queryset = filtered_assignments(assignments_for(request), script, channel)
    params = request.GET.copy()
    params.pop("page", None)
    return render(request, "netbox_shelly/assignments.html", {
        **assignment_context(request, queryset),
        "scripts": Script.objects.filter(pk__in=assignments_for(request).values("script_id")).order_by("slug"),
        "channels": Channel.objects.order_by("name").values_list("pk", "name"), "selected_script": script, "selected_channel": channel,
        "pagination_query": params.urlencode(),
    })


@register_model_view(Device, name="shelly", path="shelly")
class DeviceShellyView(ObjectView):
    queryset = Device.objects.filter(device_type__manufacturer__name__iexact=SHELLY_MANUFACTURER)
    tab = ViewTab(
        label="Shelly", permission="netbox_shelly.view_deployment",
        visible=lambda device: device.device_type.manufacturer.name.casefold() == SHELLY_MANUFACTURER.casefold(),
    )

    template_name = "netbox_shelly/application_device.html"

    def get_extra_context(self, request, instance):
        from .application_models import Deployment, Membership
        from .distribution import channel_targets

        if not request.user.has_perm("netbox_shelly.view_deployment"):
            raise PermissionDenied
        return {
            "memberships": Membership.objects.restrict(request.user, "view").filter(device=instance).select_related("channel"),
            "deployments": Deployment.objects.restrict(request.user, "view").filter(device=instance).select_related(
                "application", "desired", "installed"),
            "available": channel_targets(instance.pk).restrict(request.user, "view").select_related("application"),
            "available_channels": Channel.objects.filter(enabled=True).order_by("name"),
        }


def confirm_or_save(request, form, rows, action):
    sensitive = form.cleaned_data["channel"].confirmation or any(
        row.pk and row.channel.confirmation for row in rows
    )
    if sensitive and not in_branch() and request.POST.get("confirm") != "yes":
        return False
    try:
        with transaction.atomic(using=router.db_for_write(Assignment)):
            for row in rows:
                if row.pk:
                    current = get_object_or_404(Assignment.objects.select_for_update(), pk=row.pk)
                    if current.credential_refs and not Assignment.objects.restrict(
                        request.user, "use_credentials",
                    ).filter(pk=current.pk).exists():
                        raise PermissionDenied
                    row = current
                    row.snapshot()
                form.apply_to(row)
                row.full_clean()
                row.save()
                if not Assignment.objects.restrict(request.user, action).filter(pk=row.pk).exists():
                    raise PermissionDenied
                if row.credential_refs and not Assignment.objects.restrict(
                    request.user, "use_credentials",
                ).filter(pk=row.pk).exists():
                    raise PermissionDenied
    except (ValidationError, IntegrityError):
        form.add_error(None, "A associação é inválida ou já existe. Revê os dispositivos e a versão.")
        return False
    messages.success(request, "Configuração guardada." if not in_branch() else "Alterações guardadas na branch.")
    return True


def assignment_initial(row):
    return {key: getattr(row, key) for key in (
        "device", "script", "channel", "policy", "pinned_version", "enabled", "start_on_boot",
        "parameters", "credential_refs",
    )}


@login_required
@require_http_methods(["GET", "POST"])
def assignment_edit(request, pk=None):
    require_legacy_write()
    action = "change" if pk else "add"
    if not request.user.has_perm(f"netbox_shelly.{action}_assignment"):
        raise PermissionDenied
    devices = Device.objects.restrict(request.user, "view")
    row = get_object_or_404(assignments_for(request, action), pk=pk) if pk else None
    allow_credentials = request.user.has_perm(USE_CREDENTIALS)
    if row:
        allow_credentials = Assignment.objects.restrict(request.user, "use_credentials").filter(pk=row.pk).exists()
    if row and row.credential_refs and not allow_credentials:
        raise PermissionDenied
    initial = assignment_initial(row) if row else {"device": request.GET.get("device")}
    form = AssignmentForm(request.POST if request.method == "POST" else None,
                          initial=initial, devices=devices, assignment=row, allow_credentials=allow_credentials)
    confirm = False
    selection = []
    if request.method == "POST" and form.is_valid():
        row = row or Assignment(device=form.cleaned_data["device"], script=form.cleaned_data["script"])
        selection = [row]
        if confirm_or_save(request, form, selection, action):
            return redirect(LIST_URL)
        confirm = not form.errors
    return render(request, "netbox_shelly/edit.html", {
        "form": form, "confirm": confirm, "in_branch": in_branch(), "selection": selection,
        "title": "Editar associação" if pk else "Adicionar associação",
    })


@login_required
@permission_required("netbox_shelly.change_assignment", raise_exception=True)
@require_POST
def bulk_edit(request):
    require_legacy_write()
    try:
        ids = {int(value) for value in request.POST.getlist("selected")}
    except ValueError:
        raise Http404 from None
    if request.POST.get("all_filtered") == "yes":
        script = filter_value(request.POST, "script")
        if not script:
            raise Http404
        visible = filtered_assignments(assignments_for(request), script, filter_value(request.POST, "channel"))
        ids = set(visible.values_list("pk", flat=True))
    if not ids:
        messages.error(request, "Selecciona as associações.")
        return redirect(LIST_URL)
    rows = list(assignments_for(request, "change").filter(pk__in=ids))
    protected_ids = {row.pk for row in rows if row.credential_refs}
    if len(rows) != len(ids) or (
        protected_ids and Assignment.objects.restrict(request.user, "use_credentials").filter(
            pk__in=protected_ids,
        ).count() != len(protected_ids)
    ):
        raise PermissionDenied
    if len({row.script_id for row in rows}) != 1:
        messages.error(request, "Selecciona associações para um único script.")
        return redirect(LIST_URL)
    form = DistributionForm(request.POST if "channel" in request.POST else None,
                        initial=assignment_initial(rows[0]))
    confirm = False
    if form.is_bound and form.is_valid():
        if confirm_or_save(request, form, rows, "change"):
            return redirect(LIST_URL)
        confirm = not form.errors
    return render(request, "netbox_shelly/edit.html", {
        "form": form, "confirm": confirm, "in_branch": in_branch(),
        "selection": rows, "selected_ids": sorted(ids), "title": "Editar associações",
    })


@login_required
@permission_required(VIEW_SCRIPT, raise_exception=True)
def catalogue(request):
    versions = ScriptVersion.objects.select_related("script__repository", "channel").order_by("script__slug", "channel", "-pk")
    page = Paginator(versions, 50).get_page(request.GET.get("page"))
    return render(request, "netbox_shelly/catalogue.html", {"page_obj": page})


@login_required
@permission_required((VIEW_SCRIPT, VIEW_PROMOTION), raise_exception=True)
def promotion_history(request):
    entries = Promotion.objects.restrict(request.user, "view").select_related(
        "script__repository", "channel", "artifact__channel", "previous",
    )
    page = Paginator(entries, 50).get_page(request.GET.get("page"))
    return render(request, "netbox_shelly/promotions.html", {"page_obj": page, "in_branch": in_branch(), "legacy_write": legacy_write_allowed()})


@login_required
@permission_required((VIEW_SCRIPT, VIEW_PROMOTION, ADD_PROMOTION), raise_exception=True)
@require_http_methods(["GET", "POST"])
def promote(request, pk, restore=None):
    require_legacy_write()
    destination = None
    action = Promotion.Action.PROMOTE
    if restore:
        entry = get_object_or_404(
            Promotion.objects.restrict(request.user, "view").select_related(
                "channel", "previous__script__repository", "artifact__script__repository",
            ),
            pk=pk, review=Promotion.Review.APPROVED,
        )
        artifact = entry.previous if restore == "previous" else entry.artifact
        if artifact is None:
            raise Http404
        destination = entry.channel
        action = Promotion.Action.RESTORE
    else:
        artifact = get_object_or_404(ScriptVersion.objects.select_related("channel", "script__repository"), pk=pk)
    is_branch = in_branch()
    form = PromotionForm(request.POST if request.method == "POST" else None,
                         artifact=artifact, destination=destination)
    confirmation = None
    previous = None
    if form.is_bound and form.is_valid():
        channel_id = form.cleaned_data["channel"].pk
        lock = nullcontext(True) if is_branch else main_lock()
        with lock as acquired:
            channel = form.fields["channel"].queryset.filter(pk=channel_id).first() if acquired else None
            if not acquired:
                form.add_error(None, "Reconciliação em curso. Tenta novamente.")
            elif not channel or not Repository.objects.filter(pk=artifact.script.repository_id, enabled=True).exists():
                form.add_error(None, "A origem ou o canal de destino está suspenso.")
            else:
                previous = channel_version(artifact.script_id, channel.pk)
                signer = Signer(salt="netbox_shelly.promotion")
                previous_id = previous.pk if previous else ""
                token = signer.sign(f"{request.user.pk}:{action}:{artifact.pk}:{channel.pk}:{previous_id}")
                if previous == artifact and (restore or Promotion.objects.filter(
                    script_id=artifact.script_id, channel=channel, review=Promotion.Review.APPROVED,
                ).exists()):
                    messages.info(request, "Esta versão já está activa no canal.")
                    return redirect(PROMOTION_HISTORY_URL)
                if channel.confirmation and not is_branch and request.POST.get("confirm") != token:
                    confirmation = token
                else:
                    with transaction.atomic(using=router.db_for_write(Promotion)):
                        entry = Promotion.objects.create(
                            script=artifact.script, channel=channel, artifact=artifact,
                            previous=previous, action=action, actor=request.user.get_username(),
                            requester_id=request.user.pk,
                            review=Promotion.Review.PENDING if channel.approval else Promotion.Review.APPROVED,
                        )
                        if not Promotion.objects.restrict(request.user, "add").filter(pk=entry.pk).exists():
                            raise PermissionDenied
                    if is_branch:
                        messages.success(request, "Alteração guardada na branch.")
                    elif entry.review == Promotion.Review.PENDING:
                        messages.success(request, "Pedido registado. Aguarda aprovação.")
                    else:
                        messages.success(request, "Versão activa no canal.")
                    return redirect(PROMOTION_HISTORY_URL)
    return render(request, "netbox_shelly/promote.html", {
        "form": form, "artifact": artifact, "action": action.label, "in_branch": is_branch,
        "confirmation": confirmation, "previous": previous,
    })


@login_required
@permission_required((VIEW_SCRIPT, VIEW_PROMOTION, REVIEW_PROMOTION), raise_exception=True)
@require_POST
def review_promotion(request, pk):
    require_legacy_write()
    if in_branch():
        raise PermissionDenied
    decision = request.POST.get("decision")
    if decision not in (Promotion.Review.APPROVED, Promotion.Review.REJECTED):
        raise Http404
    with main_lock() as acquired:
        if not acquired:
            messages.error(request, "Reconciliação em curso. Tenta novamente.")
            return redirect(PROMOTION_HISTORY_URL)
        with transaction.atomic():
            entry = get_object_or_404(
                Promotion.objects.restrict(request.user, "view").restrict(request.user, "change").select_for_update(),
                pk=pk, review=Promotion.Review.PENDING,
            )
            if entry.requester_id == request.user.pk:
                raise PermissionDenied
            if decision == Promotion.Review.APPROVED:
                destinations = PromotionForm(artifact=entry.artifact).fields["channel"].queryset
                if not entry.script.repository.enabled or not destinations.filter(pk=entry.channel_id).exists():
                    messages.error(request, "A origem ou o canal de destino está suspenso.")
                    return redirect(PROMOTION_HISTORY_URL)
                current = channel_version(entry.script_id, entry.channel_id)
                if entry.previous_id != (current.pk if current else None):
                    messages.error(request, "A versão actual mudou. Rejeita este pedido e cria outro.")
                    return redirect(PROMOTION_HISTORY_URL)
            entry.snapshot()
            entry.review = decision
            entry.reviewer = request.user.get_username()
            entry.reviewed_at = timezone.now()
            entry.save()
    messages.success(request, "Decisão registada.")
    return redirect(PROMOTION_HISTORY_URL)


@login_required
@permission_required(VIEW_HISTORY, raise_exception=True)
def history(request):
    devices = Device.objects.restrict(request.user, "view").values("pk")
    installs = Installation.objects.filter(device_id__in=devices).select_related("artifact__script__repository", "artifact__channel", "channel")
    page = Paginator(installs, 50).get_page(request.GET.get("page"))
    return render(request, "netbox_shelly/history.html", {"page_obj": page, "in_branch": in_branch(), "legacy_write": legacy_write_allowed()})


@login_required
@permission_required("netbox_shelly.change_installation", raise_exception=True)
@require_POST
def resume(request, pk):
    require_legacy_write()
    if in_branch() or request.POST.get("verified") != "yes":
        raise PermissionDenied
    devices = Device.objects.restrict(request.user, "change").values("pk")
    updated = Installation.objects.filter(
        pk=pk, device_id__in=devices, resumed_at__isnull=True,
        status__in=(Status.BLOCKED, Status.RESTORED, Status.FAILED),
    ).update(resumed_at=timezone.now(), resumed_by=request.user.get_username())
    if not updated:
        raise Http404
    messages.success(request, "A instalação pode ser tentada novamente.")
    return redirect("plugins:netbox_shelly:history")


CONFIGURATION = {
    "repositorios": ("Repositórios", RepositoryForm),
    "canais": ("Canais de distribuição", ChannelForm),
    "mapeamentos": ("Mapeamentos", MappingForm),
}


@login_required
@require_http_methods(["GET", "POST"])
def configuration(request, section, pk=None):
    title, form_class = CONFIGURATION[section]
    model = form_class._meta.model
    label = model._meta.model_name
    if not request.user.has_perm(f"netbox_shelly.view_{label}"):
        raise PermissionDenied
    action = "change" if pk else "add"
    editable = legacy_write_allowed() and not in_branch() and request.user.has_perm(f"netbox_shelly.{action}_{label}")
    if not editable and (pk or request.method == "POST"):
        raise PermissionDenied
    instance = get_object_or_404(model, pk=pk) if pk else None
    form = form_class(request.POST if request.method == "POST" else None, instance=instance)
    if form.is_bound and form.is_valid():
        with main_lock() as acquired:
            if not acquired:
                form.add_error(None, "Reconciliação em curso. Tenta novamente.")
            else:
                with transaction.atomic():
                    obj = form.save()
                    if isinstance(obj, Repository):
                        Repository.objects.filter(pk=obj.pk).update(checked=None)
                    elif isinstance(obj, Mapping):
                        Repository.objects.filter(pk=obj.repository_id).update(checked=None)
                    else:
                        Repository.objects.filter(mapping__channel=obj).update(checked=None)
                messages.success(request, "Configuração guardada.")
                return redirect(f"plugins:netbox_shelly:{section}")
    rows = model.objects.all().order_by("pk")
    if model is Mapping:
        rows = rows.select_related("repository", "channel")
    for field in form.fields.values():
        if isinstance(field.widget, forms.Select):
            field.widget.attrs["class"] = "form-select"
        elif not isinstance(field.widget, forms.CheckboxInput):
            field.widget.attrs["class"] = "form-control"
    return render(request, "netbox_shelly/configuration.html", {
        "title": title, "section": section, "rows": rows, "editing": pk,
        "form": form if editable else None, "in_branch": in_branch(),
        "can_change": legacy_write_allowed() and not in_branch() and request.user.has_perm(f"netbox_shelly.change_{label}"),
        "list_url": f"plugins:netbox_shelly:{section}", "edit_url": f"plugins:netbox_shelly:{section}_edit",
        "simulation": plugin_settings()["simulate"],
    })
