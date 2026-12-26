from netbox.plugins import PluginMenu, PluginMenuItem

menu = PluginMenu(label="Shelly", groups=(
    ("Distribuição", (
        PluginMenuItem(link="plugins:netbox_shelly:assignment_list", link_text="Associações",
                       permissions=["netbox_shelly.view_assignment"]),
        PluginMenuItem(link="plugins:netbox_shelly:catalogue", link_text="Catálogo",
                       permissions=["netbox_shelly.view_script"]),
        PluginMenuItem(link="plugins:netbox_shelly:history", link_text="Instalações",
                       permissions=["netbox_shelly.view_installation"]),
    )),
), icon_class="mdi mdi-script-text-outline")
