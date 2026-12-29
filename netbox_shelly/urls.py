from django.urls import path
from django.views.generic import RedirectView

from . import application_views as application_ui, views

urlpatterns = [
    path("", RedirectView.as_view(pattern_name="plugins:netbox_shelly:application_catalogue"), name="index"),
    path("legacy/assignments/", views.assignment_list, name="assignment_list"),
    path("associacoes/adicionar/", views.assignment_edit, name="assignment_add"),
    path("associacoes/<int:pk>/", views.assignment_edit, name="assignment_edit"),
    path("associacoes/editar/", views.bulk_edit, name="bulk_edit"),
    path("catalogo/", views.catalogue, name="catalogue"),
    path("catalogo/<int:pk>/promover/", views.promote, name="promote"),
    path("promocoes/", views.promotion_history, name="promotions"),
    path("promocoes/<int:pk>/decidir/", views.review_promotion, name="review_promotion"),
    path("promocoes/<int:pk>/repor/", views.promote, {"restore": "artifact"}, name="restore"),
    path("promocoes/<int:pk>/repor-anterior/", views.promote, {"restore": "previous"}, name="restore_previous"),
    path("instalacoes/", views.history, name="history"),
    path("instalacoes/<int:pk>/retomar/", views.resume, name="resume"),
]

for section in views.CONFIGURATION:
    converter = "str" if section == "canais" else "int"
    urlpatterns.extend([
        path(f"{section}/", views.configuration, {"section": section}, name=section),
        path(f"{section}/<{converter}:pk>/", views.configuration, {"section": section}, name=f"{section}_edit"),
    ])


urlpatterns += [
    path("catalogue/", application_ui.application_catalogue, name="application_catalogue"),
    path("applications/", application_ui.applications, name="applications"),
    path("applications/<int:pk>/", application_ui.applications, name="application"),
    path("applications/<int:pk>/archive/", application_ui.archive_application, name="archive_application"),
    path("distribution-channels/", application_ui.channels, name="app_channels"),
    path("distribution-channels/add/", application_ui.edit_channel, name="app_channel_add"),
    path("distribution-channels/<str:pk>/", application_ui.channels, name="app_channel"),
    path("distribution-channels/<str:pk>/edit/", application_ui.edit_channel, name="app_channel_edit"),
    path("distribution-channels/<str:channel>/applications/add/", application_ui.edit_target, name="app_target_add"),
    path("distribution-channels/<str:channel>/applications/<int:pk>/edit/", application_ui.edit_target, name="app_target_edit"),
    path("distribution-channels/<str:channel>/devices/", application_ui.add_memberships, name="app_memberships"),
    path("distribution-channels/<str:channel>/devices/remove/", application_ui.remove_memberships, name="app_memberships_remove"),
    path("application-promotions/", application_ui.promotions, name="app_promotions"),
    path("application-promotions/new/", application_ui.promote, name="app_promote"),
    path("application-promotions/<int:pk>/review/", application_ui.review, name="app_review"),
    path("deployments/", application_ui.deployments, name="app_deployments"),
    path("deployments/<int:pk>/", application_ui.deployments, name="app_deployment"),
    path("deployments/<int:pk>/edit/", application_ui.edit_deployment, name="app_deployment_edit"),
    path("deployments/<int:pk>/operations/", application_ui.queue_operation, name="app_operation"),
    path("distribution-channels/<str:pk>/delete/", application_ui.delete, {"kind": "channel"}, name="app_channel_delete"),
]

for kind in ("application", "revision", "membership", "target"):
    urlpatterns.append(path(f"delete/{kind}/<int:pk>/", application_ui.delete, {"kind": kind}, name=f"{kind}_delete"))
