from netbox.plugins import PluginConfig


class ShellyConfig(PluginConfig):
    name = "netbox_shelly"
    verbose_name = "Shelly"
    version = "0.6.0"
    base_url = "shelly"
    min_version = "4.7.0"
    max_version = "5.0.99"
    default_settings = {
        "git_url": "",
        "git_cache": "/var/lib/netbox-shelly/repo",
        "lab_file": "",
        "reconcile_enabled": True,
        "simulate": True,
        "secret_directory": "",
    }

    def ready(self):
        super().ready()
        from . import jobs, views  # noqa: F401


config = ShellyConfig
