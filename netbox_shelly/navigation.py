from django.utils.translation import gettext_lazy as _
from netbox.plugins import PluginMenu, PluginMenuItem

menu = PluginMenu(label="Shelly", groups=(
    (_("Distribution"), (
        PluginMenuItem(link="plugins:netbox_shelly:application_catalogue", link_text=_("Catalogue"),
                       permissions=["core.view_datasource", "core.view_datafile"]),
        PluginMenuItem(link="plugins:netbox_shelly:applications", link_text=_("Applications"),
                       permissions=["netbox_shelly.view_application"]),
        PluginMenuItem(link="plugins:netbox_shelly:app_channels", link_text=_("Distribution Channels"),
                       permissions=["netbox_shelly.view_channel"]),
        PluginMenuItem(link="plugins:netbox_shelly:app_promotions", link_text=_("Promotions"),
                       permissions=["netbox_shelly.view_applicationpromotion"]),
        PluginMenuItem(link="plugins:netbox_shelly:app_deployments", link_text=_("Installations"),
                       permissions=["netbox_shelly.view_deployment"]),
    )),
), icon_class="mdi mdi-script-text-outline")
