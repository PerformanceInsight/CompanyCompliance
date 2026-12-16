"""Admin screens of Cadence Insight (no URL namespace: Admin stays open when the module is read-only)."""
from django.urls import path

from . import admin_views

urlpatterns = [
    path("admin/meeting-types/", admin_views.types, name="meeting_types"),
    path("admin/meeting-types/add/", admin_views.type_edit, name="meeting_type_add"),
    path("admin/meeting-types/<int:pk>/", admin_views.type_edit, name="meeting_type"),
    path("admin/integrations/", admin_views.integrations, name="integrations"),
    path("admin/integrations/<int:pk>/disconnect/", admin_views.disconnect, name="integration_disconnect"),
    path("integrations/<str:provider>/connect/", admin_views.connect, name="integration_connect"),
    path("integrations/<str:provider>/callback", admin_views.callback, name="integration_callback"),
]
