from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from accounts.models import Account
from .middleware import ACCOUNT_SESSION_KEY


def account_required(view):
    """Signed in AND working in an account; otherwise go and choose one."""

    @wraps(view)
    @login_required
    def wrapper(request, *args, **kwargs):
        if request.account is None:
            return redirect("choose_account")
        return view(request, *args, **kwargs)

    return wrapper


CONTACT = "Please contact your system administrator."


def _blocked(account, user):
    """Reasons this user cannot open an account they belong to (empty when they can)."""
    return [] if user.is_superuser else account.access_problems()


@login_required
def choose_account(request):
    """After sign-in: go straight in when the user has one account they can open, otherwise pick one.
    Accounts that cannot be opened are listed with the reasons."""
    rows = [{"account": a, "problems": _blocked(a, request.user)} for a in request.user.accounts()]
    open_rows = [r for r in rows if not r["problems"]]
    if len(rows) == 1 and open_rows and not request.user.is_superuser:
        request.session[ACCOUNT_SESSION_KEY] = rows[0]["account"].schema_name
        return redirect("home")
    return render(request, "core/choose_account.html", {"rows": rows, "contact": CONTACT})


@require_POST
@login_required
def set_account(request):
    account = Account.objects.filter(schema_name=request.POST.get("schema")).first()
    if account is None or not account.allows(request.user):
        problems = _blocked(account, request.user) if account and account in request.user.accounts() else []
        if problems:
            messages.error(request, f"{account.name} cannot be opened. {' '.join(problems)} {CONTACT}")
        else:
            messages.error(request, "You do not have access to that account.")
        return redirect("choose_account")
    request.session[ACCOUNT_SESSION_KEY] = account.schema_name
    return redirect("home")


@login_required
def go(request, schema):
    """Deep links in emails: /go/<schema>/?to=/path opens that page in that account, after sign-in. Someone who may
    not enter the account gets "no access", never the item; the page itself checks its own permissions too."""
    target = request.GET.get("to", "/")
    if not target.startswith("/") or target.startswith("//") or "\\" in target:
        target = "/"
    account = Account.objects.filter(schema_name=schema).first()
    if account is None or not account.allows(request.user):
        return render(request, "core/no_access.html", {"contact": CONTACT}, status=403)
    request.session[ACCOUNT_SESSION_KEY] = account.schema_name
    return redirect(target)


@account_required
def home(request):
    """Home: what is waiting on me and my open items (filled by the modules from phase 3 on)."""
    from core import modules
    from org.models import OrgNode, Person

    person = Person.for_user(request.user)
    keys = {m.key for m in modules.for_user(request)}
    extra = {}
    if "cadence" in keys:
        from cadence import home as cadence_home
        from django.utils import timezone

        extra = {"waiting": cadence_home.waiting_on(request.user, person), "my_items": cadence_home.my_items(person),
                 "my_meetings": cadence_home.my_meetings(request.user), "today": timezone.localdate()}
        mlevel = cadence_home.manager_level(request.user, request.org_node)
        if mlevel is not None:
            g = request.GET
            extra["manager"] = cadence_home.manager_view(
                request.user, mlevel, show=g.get("m_show", "overdue"), kind=g.get("m_kind", ""),
                person_pk=g.get("m_person", ""), rates=request.user.has_perm("org.view_rates"))
            extra["manager_open"] = any(k.startswith("m_") for k in g)
    if "compliance" in keys:
        from compliance import services as compliance

        level = request.org_node or OrgNode.companies().first()
        extra["compliance"] = compliance.rollup(level) if level else None
        extra["my_requirements"] = compliance.mine_needing_attention(person)
        if extra.get("manager"):
            extra["manager"]["compliance"] = compliance.rollup(extra["manager"]["node"])
    return render(request, "core/home.html", {**extra,
        "person": person, "modules": modules.for_user(request),
        "companies": OrgNode.companies().count(),
        "setup_needed": request.user.has_perm("org.change_orgnode") and not OrgNode.companies().exists(),
    })


@account_required
@require_POST
def set_level(request):
    """The level switcher in the top bar: which company or business unit the screens show (remembered per session)."""
    from org.models import OrgNode

    node = OrgNode.objects.filter(pk=request.POST.get("node"), active=True).first()
    if node is None:
        request.session.pop(LEVEL_SESSION_KEY, None)
    else:
        request.session[LEVEL_SESSION_KEY] = node.pk
    nxt = request.POST.get("next", "/")
    return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else "/")


LEVEL_SESSION_KEY = "org_node"
