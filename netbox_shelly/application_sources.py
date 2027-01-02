"""Import coherent snapshots of NetBox Data Sources."""
from django.db import transaction
from django.utils.translation import gettext as _

from core.choices import DataSourceStatusChoices
from core.models import DataFile, DataSource

from .application_models import Application, ApplicationOrigin, Observation, Revision
from .manifest import MANIFEST, MAX_FILE, ManifestError, content_digest, parse_manifest, snapshot


def file_text(data):
    try:
        return bytes(data).decode("utf-8")
    except UnicodeError:
        raise ManifestError(_("A referenced file is not UTF-8.")) from None


def source_catalogue(source, *, files=None):
    if (not source.enabled or not source.last_synced or source.status != DataSourceStatusChoices.COMPLETED
            or source.last_updated and source.last_updated > source.last_synced):
        raise ManifestError(_("The source has no successful current synchronization."))
    if files is None:
        files = DataFile.objects.all()
    candidates = files.filter(source=source, size__lte=MAX_FILE)
    manifest = candidates.filter(path=MANIFEST).values_list("data", flat=True).first()
    if manifest is None:
        raise ManifestError(_("The application manifest is missing or exceeds the size limit."))
    applications = parse_manifest(file_text(manifest))
    paths = {component["fname"] for app in applications for component in app["components"]}
    paths.update(app["doc"] for app in applications if app.get("doc"))
    # Check sizes before loading bytes from the database, including files shared by applications.
    file_sizes = dict(candidates.filter(path__in=paths).values_list("path", "size"))
    if sum(file_sizes.values()) > 16 * MAX_FILE:
        raise ManifestError(_("The synchronized catalogue exceeds the size limit."))
    contents = {path: file_text(data) for path, data in
                candidates.filter(path__in=file_sizes).values_list("path", "data")}
    result = {}
    for app in applications:
        definition = snapshot(app, contents)
        result[app["id"]] = (app, definition, content_digest(definition))
    if not DataSource.objects.filter(
        pk=source.pk, enabled=True, last_synced=source.last_synced, last_updated=source.last_updated,
        status=DataSourceStatusChoices.COMPLETED,
    ).exists():
        raise ManifestError(_("The source changed during discovery. Try again after synchronization."))
    return result


def observe(origin, source, entry):
    metadata, definition, digest = entry
    app = Application.objects.select_for_update().get(pk=origin.application_id)
    revision = app.revisions.filter(digest=digest).first()
    if revision is None:
        latest = app.revisions.first()
        revision = Revision.objects.create(
            application=app, number=latest.number + 1 if latest else 1,
            version=definition["version"], digest=digest, definition=definition,
        )
    Observation.objects.get_or_create(
        origin=origin, synced_at=source.last_synced, defaults={
            "revision": revision, "reference": str((source.parameters or {}).get("branch") or "")[:255],
        },
    )
    if app.origins.order_by("pk").first() == origin:
        metadata_values = {
            "title": metadata["title"], "description": metadata.get("description", ""),
            "classification": metadata.get("tags", []), "documentation": metadata.get("doc", ""),
        }
        changed = {key: value for key, value in metadata_values.items() if getattr(app, key) != value}
        if changed:
            app.snapshot()
            for key, value in changed.items():
                setattr(app, key, value)
            app.save(update_fields=tuple(changed) + ("last_updated",))
    origin.synced_at, origin.error = source.last_synced, ""
    origin.save(update_fields=("synced_at", "error"))
    return revision


@transaction.atomic
def import_applications(source_id, selection, *, files=None, existing=None):
    source = DataSource.objects.select_for_update(skip_locked=True, no_key=True).filter(pk=source_id).first()
    if source is None:
        raise ManifestError(_("The source is busy or was removed. Try again."))
    catalogue = source_catalogue(source, files=files)
    if not selection or not set(selection) <= catalogue.keys():
        raise ManifestError(_("Select applications from the current catalogue."))
    if existing is not None and (list(selection) != [existing.identifier] or existing.archived):
        raise ManifestError(_("The selected manifest identifier must match the existing application."))
    for identifier in sorted(set(selection)):
        entry = catalogue[identifier]
        origin = ApplicationOrigin.objects.filter(source=source, application__identifier=identifier).first()
        if existing and origin and origin.application_id != existing.pk:
            raise ManifestError(_("This source identifier is already linked to another application."))
        if origin is None:
            application = existing or Application.objects.create(identifier=identifier, title=entry[0]["title"])
            origin = ApplicationOrigin.objects.create(application=application, source=source, source_name=source.name)
        observe(origin, source, entry)


@transaction.atomic
def refresh_source(source_id):
    source = DataSource.objects.select_for_update(skip_locked=True, no_key=True).filter(pk=source_id).first()
    if (source is None or source.status != DataSourceStatusChoices.COMPLETED
            or not source.enabled or not source.last_synced):
        return
    origins = list(ApplicationOrigin.objects.filter(
        source=source, application__archived=False,
    ).exclude(synced_at=source.last_synced).select_related("application").order_by("application_id"))
    if not origins:
        return
    try:
        catalogue = source_catalogue(source)
    except ManifestError as exc:
        catalogue, error = {}, str(exc)
    else:
        error = str(_("The application is absent from the current manifest."))
    for origin in origins:
        entry = catalogue.get(origin.application.identifier)
        if entry is None:
            origin.synced_at, origin.error = source.last_synced, error[:240]
            origin.save(update_fields=("synced_at", "error"))
        else:
            observe(origin, source, entry)
