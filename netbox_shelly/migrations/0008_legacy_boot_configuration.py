from django.db import migrations, models


def boot_configuration(apps, schema_editor):
    alias = schema_editor.connection.alias
    Assignment = apps.get_model("netbox_shelly", "Assignment")
    Deployment = apps.get_model("netbox_shelly", "Deployment")
    for row in Deployment.objects.using(alias).filter(
        application__legacy_script__isnull=False,
    ).select_related("application__legacy_script").iterator():
        script = row.application.legacy_script
        flags = Assignment.objects.using(alias).filter(device_id=row.device_id, script_id=script.pk)
        value = flags.values_list("start_on_boot", flat=True).first()
        if value is not None:
            row.boot_overrides = {script.slug: value}
            row.save(update_fields=("boot_overrides",), using=alias)


class Migration(migrations.Migration):
    dependencies = [("netbox_shelly", "0007_legacy_applications")]
    operations = [
        migrations.AddField(
            model_name="deployment", name="boot_overrides",
            field=models.JSONField(blank=True, default=dict, editable=False),
        ),
        migrations.RunPython(boot_configuration, migrations.RunPython.noop),
    ]
