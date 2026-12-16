"""Account-wide sign-in settings managed by its administrators (permission access.manage_account_users): two-factor
sign-in required or optional, and resetting a login's two-factor sign-in. Inviting people and setting their groups is
on Admin > People (org/views.py).

Logins are shared between accounts (one login can enter several accounts), so an account administrator may only
reset a login that belongs to their account alone and is not a system administrator.
"""
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from accounts.models import Account, AccountMembership
from core.views import account_required

PERM = "access.manage_account_users"


def manage(view):
    @account_required
    def wrapper(request, *args, **kwargs):
        if not request.user.has_perm(PERM):
            raise PermissionDenied
        return view(request, *args, **kwargs)

    wrapper.__name__ = view.__name__
    return wrapper


def own_login(user, account):
    """May this account's administrator change the login itself (name, email, password, two-factor)?"""
    return not user.is_superuser and not user.memberships.exclude(account=account).exists()


@manage
@require_POST
def account_two_factor(request):
    """Optional or Required two-factor sign-in for this account (saved from the shared schema, as django-tenants
    only allows changing an account record there)."""
    from django_tenants.utils import get_public_schema_name, schema_context

    value = request.POST.get("two_factor")
    if value not in dict(Account.TWO_FACTOR_CHOICES):
        return redirect("security")
    with schema_context(get_public_schema_name()):
        Account.objects.filter(pk=request.account.pk).update(two_factor=value)
    if value == Account.TWO_FACTOR_REQUIRED:
        messages.success(request, "Two-factor sign-in is now required: people without it set it up at their next "
                                  "click or sign-in.")
    else:
        messages.success(request, "Two-factor sign-in is now optional.")
    return redirect("security")


@manage
@require_POST
def user_reset_two_factor(request, pk):
    from core.two_factor import reset_two_factor

    membership = get_object_or_404(AccountMembership.objects.select_related("user"), account=request.account,
                                   user_id=pk)
    user = membership.user
    if not own_login(user, request.account):
        messages.error(request, "This login is also used elsewhere: a system administrator can reset it.")
    else:
        reset_two_factor(user, request.user)
        messages.success(request, f"Two-factor sign-in reset for {user.get_full_name() or user.username}.")
    from org.models import Person

    person = Person.objects.filter(user=user).first()
    return redirect("person_edit", person.pk) if person else redirect("people")
