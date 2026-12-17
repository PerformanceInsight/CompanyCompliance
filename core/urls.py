from django.urls import path
from django.views.generic import RedirectView

from . import profile, views

urlpatterns = [
    path("", views.home, name="home"),
    path("account/", views.choose_account, name="choose_account"),
    path("account/set/", views.set_account, name="set_account"),
    path("level/", views.set_level, name="set_level"),
    path("go/<str:schema>/", views.go, name="go"),
    path("profile/", profile.profile, name="profile"),
    path("subscription/", RedirectView.as_view(pattern_name="subscription")),  # SCI's name for the Licence page
    path("profile/photo/<int:pk>/", profile.photo, name="user_photo"),
]
