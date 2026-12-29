"""Preserve 0.5.2 data while mapping each old script to its own application."""
import hashlib
import json

from django.db import migrations
from django.utils.crypto import salted_hmac


def convert(apps, schema_editor):
    alias = schema_editor.connection.alias

    def model(name):
        return apps.get_model("netbox_shelly", name).objects.using(alias)

    for script in model("Script").select_related("repository").iterator():
        app = model("Application").create(identifier=script.slug, title=script.slug, legacy_script_id=script.pk)
        revisions, current, version_hashes = {}, {}, {}
        next_number = 1
        for version in model("ScriptVersion").filter(script_id=script.pk).order_by("pk"):
            definition = {
                "version": version.version, "legacy_parameters": True,
                "components": [{"id": script.slug, "fname": script.path or f"{script.slug}.js", "code": version.source,
                                "depends_on": [], "start_on_boot": False}],
                "compatibility": {}, "parameters": {},
            }
            encoded = json.dumps(definition, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode()
            digest = hashlib.sha256(encoded).hexdigest()
            if digest not in version_hashes:
                version_hashes[digest] = model("Revision").create(
                    application_id=app.pk, number=next_number, version=version.version, digest=digest,
                    definition=definition,
                )
                next_number += 1
            revisions[version.pk] = version_hashes[digest]
            if version.current:
                current[version.channel_id] = revisions[version.pk].pk
        promotions = model("Promotion").filter(script_id=script.pk, review="approved").order_by("last_updated", "pk")
        for entry in promotions:
            current[entry.channel_id] = revisions[entry.artifact_id].pk

        assignments = list(model("Assignment").filter(script_id=script.pk))
        for channel_id in set(current) | {row.channel_id for row in assignments}:
            model("ChannelApplication").create(
                application_id=app.pk, channel_id=channel_id, revision_id=current.get(channel_id), policy="manual",
            )
        for assignment in assignments:
            if assignment.enabled:
                model("Membership").get_or_create(device_id=assignment.device_id, channel_id=assignment.channel_id)
            installed = model("Installation").filter(
                assignment_id=assignment.pk, device_id=assignment.device_id, simulated=False, status="success",
            ).select_related("artifact").order_by("-pk").first()
            slots = {}
            installed_id = None
            if installed and installed.artifact_id in revisions and installed.remote_slot is not None:
                installed_id = revisions[installed.artifact_id].pk
                fingerprint = installed.payload_fingerprint or salted_hmac(
                    "netbox_shelly.payload", installed.artifact.source, algorithm="sha256",
                ).hexdigest()
                name = (f"nbs-{script.slug}" if script.repository.legacy else
                        f"nbs-{script.pk}-{script.slug[:20]}")
                slots[script.slug] = {"slot": installed.remote_slot, "name": name, "fingerprint": fingerprint,
                                      "boot": installed.start_on_boot, "hardware_id": installed.hardware_id}
            model("Deployment").create(
                application_id=app.pk, device_id=assignment.device_id, installed_id=installed_id, hold=True,
                slots=slots, parameters=assignment.parameters, credential_refs=assignment.credential_refs,
            )


class Migration(migrations.Migration):
    dependencies = [("netbox_shelly", "0006_applications")]
    operations = [migrations.RunPython(convert)]
