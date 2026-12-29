"""Configuração do NetBox para a demonstração com Docker Compose."""
import os

ALLOWED_HOSTS = ["localhost", "127.0.0.1"]
SECRET_KEY = os.environ["SECRET_KEY"]
CENSUS_REPORTING_ENABLED = False
CSRF_COOKIE_SECURE = False
SESSION_COOKIE_SECURE = False
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": os.environ["DB_HOST"],
        "NAME": os.environ["DB_NAME"],
        "USER": os.environ["DB_USER"],
        "PASSWORD": os.environ["DB_PASSWORD"],
    },
}
REDIS = {
    "tasks": {"HOST": os.environ["REDIS_HOST"], "DATABASE": 0},
    "caching": {"HOST": os.environ["REDIS_CACHE_HOST"], "DATABASE": 1},
}
PLUGINS = ["netbox_shelly"]
PLUGINS_CONFIG = {
    "netbox_shelly": {
        "git_url": os.getenv("SHELLY_GIT_URL", ""),
        "git_cache": "/var/lib/netbox-shelly/repo",
        "simulate": os.getenv("SHELLY_SIMULATE", "1") != "0",
        "lab_file": os.getenv("SHELLY_LAB_FILE", ""),
        "secret_directory": os.getenv("SHELLY_SECRET_DIRECTORY", ""),
        "reconcile_enabled": os.getenv("SHELLY_RECONCILE", "1") == "1",
    }
}

if os.getenv("SHELLY_BRANCHING", "1") == "1":
    from netbox_branching.utilities import DynamicSchemaDict

    PLUGINS.append("netbox_branching")
    PLUGINS_CONFIG["netbox_branching"] = {}
    DATABASES = DynamicSchemaDict(DATABASES)
    DATABASE_ROUTERS = ["netbox_branching.database.BranchAwareRouter"]
