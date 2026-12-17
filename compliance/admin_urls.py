"""Admin › Compliance (no URL namespace: Admin stays open when the module is read-only)."""
from django.urls import path

from . import admin_views

urlpatterns = [
    path("admin/compliance/", admin_views.setup, name="compliance_setup"),
    path("admin/compliance/types/<int:pk>/", admin_views.type_edit, name="compliance_type"),
]
