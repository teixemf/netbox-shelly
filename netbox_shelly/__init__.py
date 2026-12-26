from netbox.plugins import PluginConfig


class ShellyConfig(PluginConfig):
    name = "netbox_shelly"
    verbose_name = "Shelly"
    version = "0.1.0"
    base_url = "shelly"
    min_version = "4.7.8"
    max_version = "4.7.8"
    default_settings = {
        "git_url": "",
        "git_cache": "/var/lib/netbox-shelly/repo",
        "lab_file": "",
        "reconcile_enabled": True,
    }

    def ready(self):
        super().ready()
        from . import jobs, views  # noqa: F401


config = ShellyConfig
