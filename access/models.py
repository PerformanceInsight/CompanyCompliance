"""Access control inside one account (these tables live in each account's schema).

Users are put into User Groups. Roles are given to groups (or to a single user where needed).
Each role holds permissions that unlock parts and functions of the app.
A user's permissions in an account = all permissions of all roles they hold there,
directly or through their groups. Nothing carries over to another account.
"""
from django.conf import settings
from django.contrib.auth.models import Permission
from django.db import models


class Role(models.Model):
    name = models.CharField(max_length=100, unique=True)
    description = models.CharField(max_length=300, blank=True)
    permissions = models.ManyToManyField(Permission, blank=True, related_name="account_roles")
    users = models.ManyToManyField(
        settings.AUTH_USER_MODEL, blank=True, related_name="account_roles",
        help_text="Give a role to a single user only where a group does not fit.",
    )

    class Meta:
        verbose_name = "role"
        verbose_name_plural = "roles"
        ordering = ["name"]
        permissions = [
            ("view_restricted_personal_data",
             "Can view restricted personal data (kept for later screens)"),
            ("manage_account_users", "Can add users to this account, set their groups and remove their access"),
        ]

    def __str__(self):
        return self.name


class UserGroup(models.Model):
    name = models.CharField(max_length=100, unique=True)
    description = models.CharField(max_length=300, blank=True)
    members = models.ManyToManyField(settings.AUTH_USER_MODEL, blank=True, related_name="account_groups")
    roles = models.ManyToManyField(Role, blank=True, related_name="groups")

    class Meta:
        verbose_name = "user group"
        verbose_name_plural = "user groups"
        ordering = ["name"]

    def __str__(self):
        return self.name


class AppliedDefault(models.Model):
    """Which default permissions have already been given to a default role, so that refreshing the defaults
    (after new screens are added) never gives back a permission an administrator took away."""

    role_name = models.CharField(max_length=100)
    permission = models.ForeignKey(Permission, on_delete=models.CASCADE, related_name="+")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["role_name", "permission"], name="applied_once")]
