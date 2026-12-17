from django.urls import path

from . import views

urlpatterns = [
    path("documents/<int:pk>/", views.download, name="document"),
    path("admin/organisation/<int:pk>/documents/", views.upload_to_level, name="level_document_add"),
]
