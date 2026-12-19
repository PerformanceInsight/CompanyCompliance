from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path
from django.views.generic import RedirectView

from compliance import certificate_views
from core import password_reset as reset
from core import two_factor as tf

# Django's admin is "Setup" (/setup/), for system administrators and reference data; the app's own set-up screens
# are Admin (/admin/, org app), as in the prototype.

urlpatterns = [
    # Setup's own sign-in page would skip two-factor: always use the app's sign-in page
    path("setup/login/", RedirectView.as_view(url="/login/", query_string=True)),
    path("setup/", admin.site.urls),
    path("login/", tf.SignIn.as_view(), name="login"),
    path("login/code/", tf.verify, name="two_factor_verify"),
    path("login/passkey/options/", tf.passkey_sign_in_options, name="two_factor_passkey_options"),
    path("login/passkey/", tf.passkey_sign_in, name="two_factor_passkey"),
    path("profile/two-factor/", tf.manage, name="two_factor"),
    path("profile/two-factor/app/", tf.app_setup, name="two_factor_app"),
    path("profile/two-factor/app/remove/", tf.app_remove, name="two_factor_app_remove"),
    path("profile/two-factor/codes/", tf.new_codes, name="two_factor_codes"),
    path("profile/two-factor/passkey/options/", tf.passkey_add_options, name="two_factor_passkey_add_options"),
    path("profile/two-factor/passkey/add/", tf.passkey_add, name="two_factor_passkey_add"),
    path("profile/two-factor/passkey/<int:pk>/remove/", tf.passkey_remove, name="two_factor_passkey_remove"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("forgot-password/", reset.ForgotPassword.as_view(), name="password_reset"),
    path("forgot-password/sent/", reset.ForgotPasswordSent.as_view(), name="password_reset_done"),
    path("forgot-password/<uidb64>/<token>/", reset.SetNewPassword.as_view(), name="password_reset_confirm"),
    path("forgot-password/done/", reset.NewPasswordSet.as_view(), name="password_reset_complete"),
    # public: what the QR code on a share certificate opens (no sign-in)
    path("verify/<str:schema>/<str:code>/", certificate_views.verify, name="certificate_verify"),
    path("", include("core.urls")),
    path("", include("access.urls")),
    path("", include("org.urls")),
    path("", include("records.urls")),
    path("", include("cadence.admin_urls")),
    path("", include("compliance.admin_urls")),
    path("meetings/", include(("cadence.urls", "cadence"))),
    path("compliance/", include(("compliance.urls", "compliance"))),
]
