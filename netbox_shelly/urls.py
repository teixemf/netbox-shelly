from django.urls import path

from . import views

urlpatterns = [
    path("", views.assignment_list, name="assignment_list"),
    path("associacoes/adicionar/", views.assignment_edit, name="assignment_add"),
    path("associacoes/<int:pk>/", views.assignment_edit, name="assignment_edit"),
    path("associacoes/editar/", views.bulk_edit, name="bulk_edit"),
    path("catalogo/", views.catalogue, name="catalogue"),
    path("instalacoes/", views.history, name="history"),
    path("instalacoes/<int:pk>/retomar/", views.resume, name="resume"),
]
