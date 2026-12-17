"""Request-level plumbing: which account the request works in, and who is saving."""
import threading

from django.db import connection

from accounts.models import Account

ACCOUNT_SESSION_KEY = "account_schema"


class AccountMiddleware:
    """Switch the database to the account the user chose after signing in.

    Every request starts in the public schema (logins, accounts). If the session names an
    account the user may enter, the connection switches to that account's schema, so every
    query in the request only sees that account's data. request.account is that Account, or None.
    The connection is always switched back to public at the end of the request.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        connection.set_schema_to_public()
        request.account = None
        request.org_node = None
        request.account_problems = []   # shown to system administrators working in a blocked account
        schema = request.session.get(ACCOUNT_SESSION_KEY)
        if schema and request.user.is_authenticated:
            account = Account.objects.filter(schema_name=schema).first()
            if account and account.allows(request.user):
                connection.set_tenant(account)
                request.account = request.tenant = account
                from org.levels import current_level

                request.org_node = current_level(request)
                if request.user.is_superuser:
                    request.account_problems = account.access_problems()
            else:
                # Membership ended, account suspended, or the subscription ran out or is over its user limit:
                # the Choose Account page says why.
                request.session.pop(ACCOUNT_SESSION_KEY, None)
        try:
            return self.get_response(request)
        finally:
            connection.set_schema_to_public()


_state = threading.local()


def get_current_user():
    return getattr(_state, "user", None)


def set_current_user(user):
    _state.user = user


class CurrentUserMiddleware:
    """Remembers the logged-in user for the current request so saves can be stamped."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        set_current_user(getattr(request, "user", None))
        try:
            return self.get_response(request)
        finally:
            set_current_user(None)
