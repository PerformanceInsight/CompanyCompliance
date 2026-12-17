from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

urlpatterns = [
    path("admin/users/<int:pk>/reset-two-factor/", views.user_reset_two_factor, name="account_user_reset_2fa"),
    path("admin/security/two-factor/", views.account_two_factor, name="account_two_factor"),
    path("password/", auth_views.PasswordChangeView.as_view(template_name="core/password_change.html",
                                                            success_url="/password/done/"), name="password_change"),
    path("password/done/", auth_views.PasswordChangeDoneView.as_view(template_name="core/password_done.html"),
         name="password_change_done"),
]
