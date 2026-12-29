from django.urls import path
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from dcim.models import Device

from ..application_models import Application, Deployment


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def applications(request):
    if not request.user.has_perm("netbox_shelly.view_application"):
        raise PermissionDenied
    rows = Application.objects.restrict(request.user, "view").values(
        "id", "identifier", "title", "description", "classification", "archived",
    )
    return Response(list(rows[:250]))


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def deployments(request):
    if not request.user.has_perm("netbox_shelly.view_deployment"):
        raise PermissionDenied
    devices = Device.objects.restrict(request.user, "view").values("pk")
    rows = Deployment.objects.restrict(request.user, "view").filter(device_id__in=devices).values(
        "id", "device_id", "application_id", "desired_id", "installed_id", "state", "checked",
    )
    return Response(list(rows[:250]))


urlpatterns = [
    path("applications/", applications, name="application-list"),
    path("deployments/", deployments, name="deployment-list"),
]
