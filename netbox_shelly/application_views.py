"""NetBox pages for the application lifecycle."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.core.signing import Signer
from django.db import IntegrityError, transaction
from django.db.models import Count, Exists, OuterRef, ProtectedError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST, require_http_methods

from core.models import DataFile, DataSource
from dcim.filtersets import DeviceFilterSet
from dcim.forms.filtersets import DeviceFilterForm
from dcim.models import Device

from .application_forms import ChannelApplicationForm, ChannelForm, DeploymentForm, PromotionBatchForm
from .application_models import (
    Application, ApplicationOrigin, ApplicationPromotion, ChannelApplication, Deployment, Membership, Operation, Revision,
)
from .application_sources import import_applications, source_catalogue
from .distribution import channel_targets, promote_revision, review_promotion, rollback_authorized
from .jobs import main_lock
from .manifest import MANIFEST, ManifestError
from .models import SHELLY_MANUFACTURER, Channel
from .views import in_branch


def url(name, *args):
    return reverse(f"plugins:netbox_shelly:{name}", args=args)


def require_main():
    if in_branch():
        raise PermissionDenied(_("Application distribution changes must be made on main."))


def shelly_devices(user):
    return Device.objects.restrict(user, "view").filter(device_type__manufacturer__name__iexact=SHELLY_MANUFACTURER)


def deployment_for(user, pk, action="view"):
    devices = Device.objects.restrict(user, "view").values("pk")
    return get_object_or_404(Deployment.objects.restrict(user, action).filter(device_id__in=devices), pk=pk)


def row_actions(rows, route):
    return [(row, url(route, row.pk)) for row in rows]


@login_required
@permission_required(("core.view_datasource", "core.view_datafile"), raise_exception=True)
@require_http_methods(["GET", "POST"])
def application_catalogue(request):
    files = DataFile.objects.restrict(request.user, "view")
    origins = DataSource.objects.restrict(request.user, "view")
    source_id = request.POST.get("source") or request.GET.get("source")
    source = get_object_or_404(origins, pk=source_id) if source_id and source_id.isdecimal() and len(source_id) < 19 else None
    if request.method == "POST":
        require_main()
        if source is None or not request.user.has_perm("netbox_shelly.add_application"):
            raise PermissionDenied
        existing = None
        if key := request.POST.get("existing"):
            if not key.isdecimal() or len(key) >= 19:
                raise Http404
            existing = get_object_or_404(Application.objects.restrict(request.user, "change"), pk=key)
        try:
            with transaction.atomic():
                selected = request.POST.getlist("applications")
                import_applications(source.pk, selected, files=files, existing=existing)
                imported = ApplicationOrigin.objects.filter(source=source, application__identifier__in=selected)
                action = "change" if existing else "add"
                allowed = Application.objects.restrict(request.user, action).values("pk")
                if imported.exclude(application_id__in=allowed).exists():
                    raise PermissionDenied
        except ManifestError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, _("Selected applications were imported."))
        return redirect(f"{url('application_catalogue')}?source={source.pk}")

    manifests = files.filter(source_id=OuterRef("pk"), path=MANIFEST)
    known_sources = ApplicationOrigin.objects.filter(
        source_id=OuterRef("pk"), application__in=Application.objects.restrict(request.user, "view"),
    )
    sources = origins.filter(Exists(manifests) | Exists(known_sources))
    catalogue, error = {}, ""
    imported = {}
    if source:
        try:
            catalogue = source_catalogue(source, files=files)
        except ManifestError as exc:
            error = str(exc)
        imported = dict(ApplicationOrigin.objects.filter(
            source=source, application__in=Application.objects.restrict(request.user, "view"),
        ).values_list("application__identifier", "application_id"))
    return render(request, "netbox_shelly/application_catalogue.html", {
        "sources": sources, "source": source, "error": error,
        "entries": [(entry[0], imported.get(identifier)) for identifier, entry in catalogue.items()],
        "existing": Application.objects.restrict(request.user, "change").filter(archived=False),
    })


@login_required
@permission_required("netbox_shelly.view_application", raise_exception=True)
def applications(request, pk=None):
    rows = Application.objects.restrict(request.user, "view")
    if pk is None:
        return render(request, "netbox_shelly/application_list.html", {
            "title": _("Applications"), "rows": row_actions(rows, "application"),
        })
    app = get_object_or_404(rows, pk=pk)
    devices = Device.objects.restrict(request.user, "view").values("pk")
    deployments = Deployment.objects.restrict(request.user, "view").filter(application=app, device_id__in=devices)
    return render(request, "netbox_shelly/application_detail.html", {
        "application": app, "revisions": app.revisions.all(), "origins": app.origins.all(),
        "repeated_versions": set(app.revisions.order_by().values("version").annotate(
            count=Count("pk"),
        ).filter(count__gt=1).values_list("version", flat=True)),
        "targets": ChannelApplication.objects.restrict(request.user, "view").filter(application=app).select_related(
            "channel", "revision"),
        "deployments": deployments.select_related("device", "desired", "installed"),
        "promotions": ApplicationPromotion.objects.restrict(request.user, "view").filter(target__application=app),
    })


@login_required
@permission_required("netbox_shelly.view_channel", raise_exception=True)
def channels(request, pk=None):
    if pk is None:
        return render(request, "netbox_shelly/application_list.html", {
            "title": _("Distribution Channels"), "rows": row_actions(Channel.objects.order_by("name"), "app_channel"),
            "add_url": url("app_channel_add") if request.user.has_perm("netbox_shelly.add_channel") else None,
        })
    channel = get_object_or_404(Channel, pk=pk)
    memberships = Membership.objects.restrict(request.user, "view").filter(
        channel=channel, device_id__in=Device.objects.restrict(request.user, "view").values("pk"),
    ).select_related("device")
    targets = ChannelApplication.objects.restrict(request.user, "view").filter(channel=channel).select_related(
        "application", "revision", "origin",
    )
    conflicts = Deployment.objects.restrict(request.user, "view").filter(
        device_id__in=memberships.values("device_id"), application_id__in=targets.values("application_id"),
        state=Deployment.State.CONFLICT,
    )
    promotions = ApplicationPromotion.objects.restrict(request.user, "view").filter(target__channel=channel)
    return render(request, "netbox_shelly/application_channel.html", {
        "channel": channel, "memberships": memberships, "targets": targets,
        "conflicts": conflicts.select_related("device", "application"), "promotions": promotions,
    })


@login_required
@require_http_methods(["GET", "POST"])
def edit_channel(request, pk=None):
    action = "change" if pk else "add"
    if not request.user.has_perm(f"netbox_shelly.{action}_channel"):
        raise PermissionDenied
    require_main()
    channel = get_object_or_404(Channel, pk=pk) if pk else None
    form = ChannelForm(request.POST if request.method == "POST" else None, instance=channel)
    if form.is_bound and form.is_valid():
        with main_lock() as acquired:
            if acquired:
                return redirect(url("app_channel", form.save().pk))
        form.add_error(None, _("Reconciliation is in progress. Try again."))
    return render(request, "netbox_shelly/application_form.html", {"title": _("Edit channel"), "form": form})


@login_required
@require_http_methods(["GET", "POST"])
def edit_target(request, channel, pk=None):
    action = "change" if pk else "add"
    if not request.user.has_perm(f"netbox_shelly.{action}_channelapplication"):
        raise PermissionDenied
    require_main()
    parent = get_object_or_404(Channel, pk=channel)
    target = get_object_or_404(ChannelApplication.objects.restrict(request.user, action), pk=pk, channel=parent) if pk else None
    form = ChannelApplicationForm(
        request.POST if request.method == "POST" else None, instance=target, user=request.user, channel=parent,
    )
    if form.is_bound and form.is_valid():
        try:
            with main_lock() as acquired, transaction.atomic():
                if acquired:
                    row = form.save()
                    if not ChannelApplication.objects.restrict(request.user, action).filter(pk=row.pk).exists():
                        raise PermissionDenied
                    return redirect(url("app_channel", parent.pk))
                form.add_error(None, _("Reconciliation is in progress. Try again."))
        except IntegrityError:
            form.add_error(None, _("The application is already linked to this channel."))
    return render(request, "netbox_shelly/application_form.html", {"title": _("Channel application"), "form": form})


@login_required
@permission_required("netbox_shelly.add_membership", raise_exception=True)
@require_http_methods(["GET", "POST"])
def add_memberships(request, channel):
    require_main()
    parent = get_object_or_404(Channel, pk=channel, enabled=True)
    filters = request.GET.copy()
    filters.pop("page", None)
    if device := request.GET.get("device"):
        filters["id"] = device
    device_filter = DeviceFilterSet(filters, queryset=shelly_devices(request.user))
    devices = device_filter.qs.order_by("name", "pk") if device_filter.is_valid() else Device.objects.none()
    signer = Signer(salt="netbox-shelly.memberships")
    selected, token = [], ""
    if request.method == "POST":
        ids = request.POST.getlist("devices")
        valid_ids = all(value.isdecimal() and len(value) < 19 for value in ids)
        selection = devices if request.POST.get("all_devices") == "yes" else (
            devices.filter(pk__in=ids) if valid_ids else devices.none()
        )
        selected = list(selection)
        if selected:
            token = signer.sign_object([str(parent.pk), request.user.pk, [row.pk for row in selected]])
            if request.POST.get("confirm") == token:
                with main_lock() as acquired, transaction.atomic():
                    if acquired:
                        for row in selected:
                            membership, _created = Membership.objects.get_or_create(channel=parent, device=row)
                            if not Membership.objects.restrict(request.user, "add").filter(pk=membership.pk).exists():
                                raise PermissionDenied
                        messages.success(request, _("Channel memberships saved."))
                        return redirect(url("app_channel", parent.pk))
                messages.error(request, _("Reconciliation is in progress. Try again."))
        else:
            messages.error(request, _("Select at least one device."))
    return render(request, "netbox_shelly/application_memberships.html", {
        "channel": parent, "filter_form": DeviceFilterForm(filters), "selected": selected, "token": token,
        "all_devices": request.POST.get("all_devices") == "yes",
        "page_obj": Paginator(devices, 50).get_page(request.GET.get("page")),
        "pagination_query": filters.urlencode(),
    })


@login_required
@permission_required("netbox_shelly.view_applicationpromotion", raise_exception=True)
def promotions(request):
    entries = ApplicationPromotion.objects.restrict(request.user, "view").select_related(
        "target__application", "target__channel", "source_channel", "revision", "previous",
    )
    return render(request, "netbox_shelly/application_promotions.html", {
        "page_obj": Paginator(entries, 50).get_page(request.GET.get("page")),
    })


@login_required
@permission_required("netbox_shelly.add_applicationpromotion", raise_exception=True)
@require_http_methods(["GET", "POST"])
def promote(request):
    require_main()
    initial = {}
    if source_id := request.GET.get("source"):
        source = get_object_or_404(Channel, pk=source_id)
        authorized = ChannelApplication.objects.restrict(request.user, "view").filter(
            channel=source, revision__isnull=False,
            application__in=Application.objects.restrict(request.user, "view").filter(archived=False),
        )
        initial = {"source": source, "revisions": list(authorized.values_list("revision_id", flat=True))}
    form = PromotionBatchForm(
        request.POST if request.method == "POST" else None, user=request.user, initial=initial,
    )
    preview, token = [], ""
    if form.is_bound and form.is_valid():
        data = form.cleaned_data
        revisions = list(data["revisions"])
        with main_lock() as acquired:
            if not acquired:
                form.add_error(None, _("Reconciliation is in progress. Try again."))
            else:
                target_map = {target.application_id: target for target in
                              ChannelApplication.objects.restrict(request.user, "view").filter(channel=data["target"])}
                if not all(revision.application_id in target_map for revision in revisions):
                    form.add_error("revisions", _("Link each application to the destination channel first."))
                else:
                    preview = [(target_map[revision.application_id], revision) for revision in revisions]
                    signer = Signer(salt="netbox-shelly.promotions")
                    token = signer.sign_object([
                        request.user.pk, data["source"].pk if data["source"] else None, data["reason"],
                        [(target.pk, target.revision_id, revision.pk) for target, revision in preview],
                    ])
                    if request.POST.get("confirm") == token:
                        try:
                            with transaction.atomic():
                                for target, revision in preview:
                                    entry = promote_revision(target, revision, request.user.get_username(), data["reason"],
                                                             source_channel=data["source"], requester=request.user.pk)
                                    if entry and not ApplicationPromotion.objects.restrict(
                                        request.user, "add",
                                    ).filter(pk=entry.pk).exists():
                                        raise PermissionDenied
                        except ValidationError as exc:
                            form.add_error(None, exc)
                        else:
                            return redirect(url("app_promotions"))
    return render(request, "netbox_shelly/application_form.html", {
        "title": _("Promote revisions"), "form": form, "preview": preview, "token": token,
    })


@login_required
@permission_required("netbox_shelly.review_applicationpromotion", raise_exception=True)
@require_POST
def review(request, pk):
    require_main()
    promotion = get_object_or_404(ApplicationPromotion.objects.restrict(request.user, "review"), pk=pk)
    decision = request.POST.get("decision")
    if decision not in ("approve", "reject"):
        raise Http404
    with main_lock() as acquired:
        if acquired:
            try:
                review_promotion(promotion, request.user, decision == "approve")
            except ValidationError as exc:
                messages.error(request, " ".join(exc.messages))
        else:
            messages.error(request, _("Reconciliation is in progress. Try again."))
    return redirect(url("app_promotions"))


@login_required
@permission_required("netbox_shelly.view_deployment", raise_exception=True)
def deployments(request, pk=None):
    if pk is None:
        devices = Device.objects.restrict(request.user, "view").values("pk")
        rows = Deployment.objects.restrict(request.user, "view").filter(device_id__in=devices)
        return render(request, "netbox_shelly/application_deployments.html", {
            "page_obj": Paginator(rows.select_related("device", "application", "desired", "installed"), 50).get_page(
                request.GET.get("page")),
        })
    row = deployment_for(request.user, pk)
    operations = row.operations.select_related("revision")
    return render(request, "netbox_shelly/application_deployment.html", {
        "deployment": row, "page_obj": Paginator(operations, 50).get_page(request.GET.get("page")),
    })


@login_required
@permission_required("netbox_shelly.change_deployment", raise_exception=True)
@require_http_methods(["GET", "POST"])
def edit_deployment(request, pk):
    require_main()
    row = deployment_for(request.user, pk, "change")
    allow_credentials = Deployment.objects.restrict(request.user, "use_credentials").filter(pk=pk).exists()
    if row.credential_refs and not allow_credentials:
        raise PermissionDenied
    was_intervention = row.state == Deployment.State.INTERVENTION
    form = DeploymentForm(request.POST if request.method == "POST" else None, instance=row)
    if not allow_credentials:
        form.fields["credential_refs"].disabled = True
    if form.is_bound and form.is_valid():
        with main_lock() as acquired:
            if acquired:
                saved = form.save()
                if was_intervention and not saved.hold:
                    saved.state, saved.detail = Deployment.State.UNKNOWN, ""
                    saved.save(update_fields=("state", "detail"))
                return redirect(url("app_deployment", pk))
        form.add_error(None, _("Reconciliation is in progress. Try again."))
    return render(request, "netbox_shelly/application_form.html", {"title": _("Equipment parameters"), "form": form})


@login_required
@require_POST
def queue_operation(request, pk):
    require_main()
    action = request.POST.get("action")
    if action not in Operation.Action.values:
        raise Http404
    row = deployment_for(request.user, pk, action)
    with main_lock() as acquired:
        if not acquired:
            messages.error(request, _("Reconciliation is in progress. Try again."))
            return redirect(url("app_deployment", pk))
        channel_entries = list(channel_targets(row.device_id, row.application_id))
        targets = {entry.revision for entry in channel_entries}
        if len(targets) > 1:
            messages.error(request, _("Resolve the channel conflict before requesting an operation."))
            return redirect(url("app_deployment", pk))
        revision = next(iter(targets), None)
        if action == Operation.Action.ROLLBACK:
            key = request.POST.get("revision", "")
            if not key.isdecimal() or len(key) >= 19:
                raise Http404
            revision = get_object_or_404(row.application.revisions, pk=key)
            if not channel_entries and revision.pk != row.installed_id and not row.operations.filter(
                revision=revision, state=Operation.State.COMPLETE,
            ).exists():
                messages.error(request, _("Only a previously installed revision can be restored without a channel."))
                return redirect(url("app_deployment", pk))
            if not rollback_authorized(revision, channel_entries):
                messages.error(request, _("This rollback requires a channel promotion first."))
                return redirect(url("app_deployment", pk))
        elif action == Operation.Action.UNINSTALL:
            revision = None
        elif revision is None:
            messages.error(request, _("No revision is authorized."))
            return redirect(url("app_deployment", pk))
        if (action == Operation.Action.INSTALL and row.installed_id
                or action == Operation.Action.UPDATE and not row.installed_id):
            messages.error(request, _("The requested action does not match the installation state."))
            return redirect(url("app_deployment", pk))
        try:
            Operation.objects.create(deployment=row, revision=revision, action=action, actor=request.user.get_username())
        except IntegrityError:
            messages.error(request, _("An operation is already queued for this application."))
    return redirect(url("app_deployment", pk))


@login_required
@require_POST
def delete(request, pk, kind):
    require_main()
    model, destination = {
        "channel": (Channel, "app_channels"), "application": (Application, "applications"),
        "revision": (Revision, "applications"), "membership": (Membership, "app_channels"),
        "target": (ChannelApplication, "app_channels"),
    }[kind]
    if not request.user.has_perm(f"netbox_shelly.delete_{model._meta.model_name}"):
        raise PermissionDenied
    queryset = model.objects.all()
    if hasattr(queryset, "restrict"):
        queryset = queryset.restrict(request.user, "delete")
    obj = get_object_or_404(queryset, pk=pk)
    if kind == "revision" and not Application.objects.restrict(
        request.user, "view",
    ).filter(pk=obj.application_id).exists():
        raise PermissionDenied
    if kind in ("target", "membership"):
        destination_url = url("app_channel", obj.channel_id)
    elif kind == "revision":
        destination_url = url("application", obj.application_id)
    else:
        destination_url = url(destination)
    with main_lock() as acquired:
        if acquired:
            try:
                obj.delete()
            except ProtectedError:
                messages.error(request, _("This object is referenced. Disable or archive it instead."))
                if kind in ("channel", "application"):
                    return redirect(url("app_channel" if kind == "channel" else "application", pk))
        else:
            messages.error(request, _("Reconciliation is in progress. Try again."))
    return redirect(destination_url)


@login_required
@permission_required("netbox_shelly.change_application", raise_exception=True)
@require_POST
def archive_application(request, pk):
    require_main()
    app = get_object_or_404(Application.objects.restrict(request.user, "change"), pk=pk)
    with main_lock() as acquired:
        if acquired:
            app.archived = request.POST.get("archive") == "yes"
            app.save(update_fields=("archived", "last_updated"))
        else:
            messages.error(request, _("Reconciliation is in progress. Try again."))
    return redirect(url("application", pk))


@login_required
@permission_required("netbox_shelly.delete_membership", raise_exception=True)
@require_POST
def remove_memberships(request, channel):
    require_main()
    parent = get_object_or_404(Channel, pk=channel)
    ids = set(request.POST.getlist("memberships"))
    if not ids or not all(identifier.isdecimal() and len(identifier) < 19 for identifier in ids):
        raise Http404
    with main_lock() as acquired, transaction.atomic():
        if not acquired:
            messages.error(request, _("Reconciliation is in progress. Try again."))
            return redirect(url("app_channel", parent.pk))
        rows = Membership.objects.restrict(request.user, "delete").filter(
            channel=parent, pk__in=ids, device_id__in=Device.objects.restrict(request.user, "view").values("pk"),
        )
        if rows.count() != len(ids):
            raise PermissionDenied
        rows.delete()
    return redirect(url("app_channel", parent.pk))
