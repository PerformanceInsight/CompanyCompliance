"""Admin › Meeting Types and Admin › Integrations (the customer's Admin area, not Django's Setup)."""
from django.contrib import messages
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from accounts.models import Account
from cadence import calendars
from cadence.forms import MeetingTypeForm
from cadence.models import CalendarConnection, MeetingType
from core.middleware import ACCOUNT_SESSION_KEY
from core.views import account_required
from org.models import OrgNode
from org.views import needs


def _company(request):
    node = request.org_node
    return node.company if node is not None else OrgNode.companies().first()


@needs("cadence.view_meetingtype")
def types(request):
    company = _company(request)
    rows = MeetingType.objects.filter(company=company) if company else MeetingType.objects.none()
    return render(request, "cadence/admin_types.html", {"admin_section": "types", "rows": rows,
                                                        "company": company})


@needs("cadence.view_meetingtype")
def type_edit(request, pk=None):
    company = _company(request)
    instance = get_object_or_404(MeetingType, pk=pk) if pk else MeetingType(company=company)
    can_change = request.user.has_perm("cadence.change_meetingtype" if pk else "cadence.add_meetingtype")
    form = MeetingTypeForm(request.POST or None, instance=instance, company=instance.company)
    if not can_change:
        for f in form.fields.values():
            f.disabled = True
    if request.method == "POST":
        if not can_change:
            raise PermissionDenied
        if form.is_valid():
            t = form.save()
            messages.success(request, f"Saved {t}. Changes apply to meetings sent from now on.")
            return redirect("meeting_types")
    groups = [
        ("Meeting Type", ["name", "body", "active", "default_minutes", "default_group", "members_are_key"]),
        ("Starting Point", ["purpose", "objectives", "fixed_points_text", "previous_minutes_step",
                            "next_meeting_step"]),
        ("Agenda and Recording", ["chair_approves_agenda", "record_default", "notify_over", "tabling_cutoff_hours",
                                  "review_days"]),
        ("Quorum", ["quorum_basis", "quorum_value", "quorum_of", "inquorate_rule"]),
        ("Votes and Resolutions", ["vote_basis", "ordinary_percent", "special_percent"]),
    ]
    return render(request, "cadence/admin_type.html", {
        "admin_section": "types", "form": form, "t": instance, "can_change": can_change,
        "groups": [(title, [form[f] for f in names]) for title, names in groups]})


# -- Integrations

@needs("cadence.view_calendarconnection")
def integrations(request):
    company = _company(request)
    conns = {c.provider: c for c in CalendarConnection.objects.filter(company=company)} if company else {}
    cards = []
    what = {"microsoft": "Outlook calendar invites with a Teams link. Invites go out from the connected account's "
                         "calendar, with everyone invited.",
            "zoho": "Zoho Calendar invites with a Zoho Meeting link. Invites go out from the connected account's "
                    "calendar, with everyone invited.",
            "zoho_sign": "Signed minutes and resolutions through Zoho Sign, when the company's signature rule asks "
                         "for an electronic signature. Requests go out from the connected Zoho Sign account; the "
                         "chair or signatories get an email from Zoho to sign."}
    for provider, label in CalendarConnection.PROVIDERS:
        cards.append({"provider": provider, "label": label, "conn": conns.get(provider),
                      "configured": calendars.configured(provider), "what": what[provider]})
    return render(request, "cadence/admin_integrations.html", {
        "admin_section": "integrations", "company": company, "cards": cards,
        "can_change": request.user.has_perm("cadence.add_calendarconnection"),
        "redirects": sorted({calendars.redirect_uri(p) for p, _ in CalendarConnection.PROVIDERS})})


@needs("cadence.add_calendarconnection")
@require_POST
def connect(request, provider):
    if provider not in dict(CalendarConnection.PROVIDERS):
        raise PermissionDenied
    company = _company(request)
    if company is None or not calendars.configured(provider):
        messages.error(request, "This connection isn't set up on the server yet (see the note below).")
        return redirect("integrations")
    state = signing.dumps({"schema": request.account.schema_name, "company": company.pk, "user": request.user.pk,
                           "provider": provider}, salt="calendar-connect")
    return redirect(calendars.oauth_url(provider, state))


@account_required
def callback(request, provider):
    """Microsoft and Zoho send the sign-in back here (one fixed address for every account; the signed state says
    which account and company it is for)."""
    try:
        state = signing.loads(request.GET.get("state", ""), salt="calendar-connect", max_age=900)
    except signing.BadSignature:
        messages.error(request, "That sign-in link has expired. Please connect again.")
        return redirect("integrations")
    if state.get("user") != request.user.pk or calendars.redirect_uri(state.get("provider", "")) != \
            calendars.redirect_uri(provider):
        raise PermissionDenied
    provider = state["provider"]       # Zoho Sign comes back on the Zoho address
    if provider not in dict(CalendarConnection.PROVIDERS):
        raise PermissionDenied
    account = Account.objects.filter(schema_name=state["schema"]).first()
    if account is None or not account.allows(request.user):
        raise PermissionDenied
    if request.account is None or request.account.pk != account.pk:
        request.session[ACCOUNT_SESSION_KEY] = account.schema_name
        connection.set_tenant(account)
        request.account = account
    if not request.user.has_perm("cadence.add_calendarconnection"):
        raise PermissionDenied
    company = get_object_or_404(OrgNode, pk=state["company"], level=OrgNode.COMPANY)
    try:
        fields = calendars.finish_oauth(provider, request.GET)
    except calendars.CalendarError as exc:
        messages.error(request, f"The connection didn't work: {exc}")
        return redirect("integrations")
    CalendarConnection.objects.update_or_create(company=company, provider=provider,
                                                defaults={**fields, "connected_by": request.user, "last_error": ""})
    messages.success(request, f"Connected {dict(CalendarConnection.PROVIDERS)[provider]} for {company}.")
    return redirect("integrations")


@needs("cadence.delete_calendarconnection")
@require_POST
def disconnect(request, pk):
    conn = get_object_or_404(CalendarConnection, pk=pk)
    conn.delete()
    if conn.provider == CalendarConnection.ZOHO_SIGN:
        messages.success(request, "Disconnected Zoho Sign. Minutes and resolutions are signed in the app; requests "
                                  "already sent stay with Zoho until they are signed or cancelled there.")
    else:
        messages.success(request, f"Disconnected {conn.get_provider_display()}. New invites go out by email with a "
                                  "calendar attachment.")
    return redirect("integrations")
