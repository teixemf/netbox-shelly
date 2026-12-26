from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, router, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST, require_http_methods

from dcim.models import Device
from netbox.views.generic import ObjectView
from utilities.views import ViewTab, register_model_view

from .catalogue import target_for
from .forms import AssignmentForm, DistributionForm
from .models import Assignment, Channel, Installation, Script, ScriptVersion, Status


LIST_URL = "plugins:netbox_shelly:assignment_list"
VIEW_ASSIGNMENT = "netbox_shelly.view_assignment"
VIEW_HISTORY = "netbox_shelly.view_installation"

try:
    from netbox_branching.contextvars import active_branch
except ImportError:
    active_branch = None


def in_branch():
    return active_branch is not None and active_branch.get() is not None


def assignments_for(request, action="view"):
    devices = Device.objects.restrict(request.user, "view").values("pk")
    return Assignment.objects.restrict(request.user, action).filter(device_id__in=devices).select_related(
        "device", "script", "pinned_version",
    )


def filter_value(data, key):
    value = data.get(key, "")
    if key == "script":
        return value if value.isascii() and value.isdecimal() and len(value) < 19 else ""
    return value if value in Channel.values else ""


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
    return {"rows": rows, "page_obj": page, "in_branch": in_branch()}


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
        "channels": Channel.choices, "selected_script": script, "selected_channel": channel,
        "pagination_query": params.urlencode(),
    })


@register_model_view(Device, name="shelly", path="shelly")
class DeviceShellyView(ObjectView):
    queryset = Device.objects.all()
    tab = ViewTab(label="Shelly", permission=VIEW_ASSIGNMENT)

    template_name = "netbox_shelly/device.html"

    def get_extra_context(self, request, instance):
        if not request.user.has_perm(VIEW_ASSIGNMENT):
            raise PermissionDenied
        return assignment_context(request, assignments_for(request).filter(device=instance))


def confirm_or_save(request, form, rows, action):
    sensitive = form.cleaned_data["channel"] == Channel.PRD or any(
        row.channel == Channel.PRD for row in rows
    )
    # Real e simulado usam a mesma decisão em PRD. Dentro da branch o merge é a confirmação.
    if sensitive and not in_branch() and request.POST.get("confirm") != "yes":
        return False
    try:
        with transaction.atomic(using=router.db_for_write(Assignment)):
            for row in rows:
                if row.pk:
                    row.snapshot()
                form.apply_to(row)
                row.full_clean()
                row.save()
                if not Assignment.objects.restrict(request.user, action).filter(pk=row.pk).exists():
                    raise PermissionDenied
    except (ValidationError, IntegrityError):
        form.add_error(None, "A associação é inválida ou já existe. Revê os dispositivos e a versão.")
        return False
    messages.success(request, "Configuração guardada." if not in_branch() else "Alterações guardadas na branch.")
    return True


def assignment_initial(row):
    return {key: getattr(row, key) for key in (
        "device", "script", "channel", "policy", "pinned_version", "enabled", "start_on_boot",
    )}


@login_required
@require_http_methods(["GET", "POST"])
def assignment_edit(request, pk=None):
    action = "change" if pk else "add"
    if not request.user.has_perm(f"netbox_shelly.{action}_assignment"):
        raise PermissionDenied
    devices = Device.objects.restrict(request.user, "view")
    row = get_object_or_404(assignments_for(request, action), pk=pk) if pk else None
    initial = assignment_initial(row) if row else {"device": request.GET.get("device"), "channel": Channel.DEV}
    form = AssignmentForm(request.POST if request.method == "POST" else None,
                          initial=initial, devices=devices, assignment=row)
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
    if len(rows) != len(ids):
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
@permission_required("netbox_shelly.view_script", raise_exception=True)
def catalogue(request):
    versions = ScriptVersion.objects.select_related("script").order_by("script__slug", "channel", "-pk")
    page = Paginator(versions, 50).get_page(request.GET.get("page"))
    return render(request, "netbox_shelly/catalogue.html", {"page_obj": page})


@login_required
@permission_required(VIEW_HISTORY, raise_exception=True)
def history(request):
    devices = Device.objects.restrict(request.user, "view").values("pk")
    installs = Installation.objects.filter(device_id__in=devices).select_related("artifact__script")
    page = Paginator(installs, 50).get_page(request.GET.get("page"))
    return render(request, "netbox_shelly/history.html", {"page_obj": page, "in_branch": in_branch()})


@login_required
@permission_required("netbox_shelly.change_installation", raise_exception=True)
@require_POST
def resume(request, pk):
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
