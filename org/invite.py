"""Inviting users: an emailed link to set a password (works once, for INVITE_DAYS), or, for an email that already
has a login (logins are shared between accounts and PI apps), an email saying they now have access here.

Nothing is typed in for the person: no first password is chosen by the administrator.
"""
from django.conf import settings
from django.core import signing
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from accounts.models import AccountMembership, User
from org.models import Person
from records import notify

SALT = "org.invite"


def token_for(user):
    # The end of the password hash is in the token: once a password is set, the link stops working.
    return signing.dumps({"u": user.pk, "p": user.password[-16:]}, salt=SALT)


def user_for(token):
    """The login an invitation link is for, or None when it is wrong, used or older than INVITE_DAYS."""
    try:
        data = signing.loads(token, salt=SALT, max_age=settings.INVITE_DAYS * 86400)
    except signing.BadSignature:
        return None
    user = User.objects.filter(pk=data.get("u"), is_active=True).first()
    if user is None or user.password[-16:] != data.get("p"):
        return None
    return user


def existing_login(email):
    return User.objects.filter(Q(email__iexact=email) | Q(username__iexact=email)).first()


@transaction.atomic
def invite(account, inviter, *, email, first_name, last_name="", groups=(), home=None, job_title="",
           cadence_access=True, compliance_access=False):
    """Give someone access to this account and email them. Returns (person, created_login).
    Refused beyond a module's user limit (core/licence.py, via the Person pre_save check)."""
    email = email.strip()
    user = existing_login(email)
    created = user is None
    if created:
        user = User(username=email.lower(), email=email, first_name=first_name, last_name=last_name)
        user.set_unusable_password()
        user.save()
    AccountMembership.objects.update_or_create(user=user, account=account, defaults={"active": True})
    person = Person.objects.filter(user=user).first() or Person(user=user)
    person.kind, person.active = Person.USER, True
    person.first_name = user.first_name or first_name
    person.last_name = user.last_name or last_name
    person.email = user.email or email
    person.job_title = job_title or person.job_title
    person.home = home or person.home
    person.cadence_access, person.compliance_access = cadence_access, compliance_access
    person.invited = timezone.now()
    person.save()
    for g in groups:
        g.members.add(user)
    send_invitation(account, inviter, person, created)
    return person, created


def send_invitation(account, inviter, person, new_login):
    who = inviter.get_full_name() or inviter.username
    if new_login:
        url = settings.SITE_URL.rstrip("/") + reverse("invite_accept", args=[token_for(person.user)])
        return notify.send(
            account=account, email=person.email, person=person, kind="invitation",
            subject=f"{who} invited you to {settings.APP_NAME}",
            heading="You Are Invited", greeting=f"Hi {person.first_name},",
            paragraphs=[f"{who} invited you to {account.name} in {settings.APP_NAME}.",
                        f"Click the button to choose your password. The link works once, for "
                        f"{settings.INVITE_DAYS} days. Your sign-in name is {person.user.username}."],
            button_url=url, button_text="Choose a Password")
    return notify.send(
        account=account, email=person.email, person=person, kind="access_added", link="/",
        subject=f"You now have access to {account.name}",
        heading="New Access", greeting=f"Hi {person.first_name},",
        paragraphs=[f"{who} gave you access to {account.name} in {settings.APP_NAME}. Sign in with your existing "
                    f"login ({person.user.username})."],
        button_text=f"Open {account.name}")
