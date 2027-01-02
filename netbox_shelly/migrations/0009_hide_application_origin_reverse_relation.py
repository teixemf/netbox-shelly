from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("netbox_shelly", "0008_legacy_boot_configuration")]
    operations = [
        migrations.AlterField(
            model_name="applicationorigin",
            name="source",
            field=models.ForeignKey(
                null=True, on_delete=models.SET_NULL, related_name="+", to="core.datasource",
            ),
        ),
    ]
