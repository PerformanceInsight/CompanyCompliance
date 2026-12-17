from django.urls import path

from . import views

urlpatterns = [
    path("", views.landing, name="landing"),
    path("requirements/new/", views.requirement_new, name="requirement_new"),
    path("requirements/<int:pk>/", views.requirement, name="requirement"),
    path("requirements/<int:pk>/edit/", views.requirement_edit, name="requirement_edit"),
]
