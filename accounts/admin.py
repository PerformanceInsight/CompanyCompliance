"""Shared tables: only system administrators (superusers) see these."""
from django import forms
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.contrib.auth.forms import AdminUserCreationForm, UserChangeForm
from django.utils.html import format_html
from django.contrib.auth.models import Group
from django_tenants.utils import get_public_schema_name, schema_context

from .cleanup import delete_users
from .models import Account, AccountMembership, SecurityEvent, Subscription, User


class SystemAdminOnly:
    def has_module_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    has_add_permission = has_change_permission = has_delete_permission = has_view_permission


class MembershipInline(admin.TabularInline):
    model = AccountMembership
    extra = 0
    autocomplete_fields = ["account"]


PHOTO_HELP = "JPG or PNG, up to 10 MB. A photo of the face works best; it is cropped to a square and shown in a circle."


class PhotoFields(forms.Form):
    """The Photo section of Setup → Users (add and change): a new photo, or remove the current one."""
    photo_upload = forms.ImageField(label="New photo", required=False, help_text=PHOTO_HELP,
                                    widget=forms.FileInput(attrs={"accept": "image/*"}))
    remove_photo = forms.BooleanField(label="Remove photo", required=False)

    def clean_photo_upload(self):
        from core.profile import check_photo

        upload = self.cleaned_data.get("photo_upload")
        if upload:
            check_photo(upload)
        return upload


class UserPhotoChangeForm(UserChangeForm):
    photo_upload = PhotoFields.base_fields["photo_upload"]
    remove_photo = PhotoFields.base_fields["remove_photo"]
    clean_photo_upload = PhotoFields.clean_photo_upload


class UserPhotoCreationForm(AdminUserCreationForm):
    photo_upload = PhotoFields.base_fields["photo_upload"]
    clean_photo_upload = PhotoFields.clean_photo_upload


@admin.register(User)
class UserAdmin(SystemAdminOnly, DjangoUserAdmin):
    # Global groups and user permissions are not used: roles are set per account.
    fieldsets = (
        (None, {"fields": ("username", "password")}),
        ("Personal Info", {"fields": ("first_name", "last_name", "email")}),
        ("Access", {"fields": ("is_active", "is_staff", "is_superuser"),
                    "description": "Staff may open the setup screens. Superusers are system administrators "
                                   "and may enter every account. Roles are given inside each account."}),
        ("Photo", {"fields": ("current_photo", "photo_upload", "remove_photo")}),
        ("Important Dates", {"fields": ("last_login", "date_joined")}),
    )
    add_fieldsets = (
        (None, {"classes": ("wide",), "fields": ("username", "usable_password", "password1", "password2")}),
        ("Photo", {"classes": ("wide",), "fields": ("photo_upload",)}),
    )
    form = UserPhotoChangeForm
    add_form = UserPhotoCreationForm
    readonly_fields = ("current_photo",)
    list_display = ("avatar", "username", "email", "first_name", "last_name", "is_staff", "two_factor")
    actions = ["reset_two_factor"]

    @admin.display(description="Two-factor", boolean=True)
    def two_factor(self, obj):
        return obj.has_two_factor

    @admin.action(description="Reset two-factor sign-in (lost phone)")
    def reset_two_factor(self, request, queryset):
        from core.two_factor import reset_two_factor

        for user in queryset:
            reset_two_factor(user, request.user)
        self.message_user(request, f"Two-factor sign-in reset for {queryset.count()} login(s): they set it up again "
                                   "after signing in with their password.")
    list_display_links = ("avatar", "username")
    list_filter = ("is_active", "is_staff", "is_superuser")
    inlines = [MembershipInline]

    @admin.display(description="")
    def avatar(self, obj):
        from core.profile import avatar_html

        return avatar_html(obj, 28)

    @admin.display(description="Current photo")
    def current_photo(self, obj):
        from core.profile import avatar_html

        if obj is None or not obj.pk:
            return "No photo yet"
        if obj.photo:
            return avatar_html(obj, 96)
        return format_html('{} <span style="margin-left:8px">No photo yet: the initials are shown.</span>',
                           avatar_html(obj, 40))

    def save_model(self, request, obj, form, change):
        from core.profile import change_photo

        super().save_model(request, obj, form, change)
        upload = form.cleaned_data.get("photo_upload")
        if upload or form.cleaned_data.get("remove_photo"):
            change_photo(obj, upload, form.cleaned_data.get("remove_photo"))

    # A login is linked to records inside every account it was used in; clear those links first (see cleanup.py).
    def delete_model(self, request, obj):
        delete_users([obj])

    def delete_queryset(self, request, queryset):
        delete_users(queryset)


class SubscriptionInline(admin.TabularInline):
    """Read-only: a subscription comes only from the account's licence (its Subscription page or the licensing
    service), never typed in or deleted here. Without one the account falls back to its free licence."""
    model = Subscription
    extra = 0
    can_delete = False
    fields = readonly_fields = ("module", "plan", "start_date", "end_date", "user_limit", "limits", "licence_id",
                                "licence_email", "licence_status", "checked_at")

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(Account)
class AccountAdmin(SystemAdminOnly, admin.ModelAdmin):
    list_display = ("name", "schema_name", "status", "two_factor", "created")
    list_filter = ("status", "two_factor")
    search_fields = ("name", "schema_name")
    inlines = [SubscriptionInline]

    def get_readonly_fields(self, request, obj=None):
        # The schema name is fixed once the schema exists.
        return ("schema_name", "org_name", "created") if obj else ("org_name", "created")

    # django-tenants only lets an account record be created or changed from the shared (public) schema or from
    # that account's own schema. Setup normally runs inside the account being worked in, so saving or deleting
    # another account (or adding a new one) is done from the shared schema; the working account is restored after.
    def save_model(self, request, obj, form, change):
        with schema_context(get_public_schema_name()):
            super().save_model(request, obj, form, change)

    def has_delete_permission(self, request, obj=None):
        # An account is never deleted here: deleting it would cut its data off (and its memberships and
        # subscription with it). Close an account by setting its Status to Suspended.
        return False


@admin.register(AccountMembership)
class AccountMembershipAdmin(SystemAdminOnly, admin.ModelAdmin):
    list_display = ("user", "account", "active")
    list_filter = ("account", "active")
    search_fields = ("user__username", "user__first_name", "user__last_name", "account__name")
    autocomplete_fields = ["user", "account"]


# Django's global groups are not used (permissions come from each account's User Groups and Roles).
admin.site.unregister(Group)


# Failed sign-ins and lockouts (django-axes) are for all logins, so only system administrators see them.
from axes.admin import AccessAttemptAdmin, AccessFailureLogAdmin, AccessLogAdmin  # noqa: E402
from axes.models import AccessAttempt, AccessFailureLog, AccessLog  # noqa: E402

for _model, _admin in ((AccessAttempt, AccessAttemptAdmin), (AccessLog, AccessLogAdmin),
                       (AccessFailureLog, AccessFailureLogAdmin)):
    if admin.site.is_registered(_model):
        admin.site.unregister(_model)
    admin.site.register(_model, type(_admin.__name__, (SystemAdminOnly, _admin), {}))


@admin.register(SecurityEvent)
class SecurityEventAdmin(admin.ModelAdmin):
    """Security log: read only. A system administrator sees every login's events; someone with 'Can view security
    log entry' (account Administrators by default) sees the events of their account's logins only."""

    list_display = ("at", "username", "event", "detail", "actor", "ip_address")
    list_filter = ("event",)
    search_fields = ("username", "ip_address", "detail")
    date_hierarchy = "at"
    readonly_fields = [f.name for f in SecurityEvent._meta.fields]
    list_per_page = 100

    def _may_view(self, request):
        user = request.user
        return user.is_active and (user.is_superuser or user.has_perm("accounts.view_securityevent"))

    def has_module_permission(self, request):
        return self._may_view(request)

    def has_view_permission(self, request, obj=None):
        return self._may_view(request)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related("actor")
        if request.user.is_superuser:
            return qs
        account = getattr(request, "account", None)
        if account is None:
            return qs.none()
        return qs.filter(user__memberships__account=account).distinct()
