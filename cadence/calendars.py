"""Calendar invites and online meeting links (design: Integrations; spikes in project files spikes/release1/).

Every provider sits behind the same small adapter, so the meeting workflow doesn't care which one a company uses:
`create(meeting)` → (event id, join link), `move(meeting)`, `cancel(meeting, note)`, `replies(meeting)`.

Calendar replies (`replies`): the worker reads each attendee's Accept / Tentative / Decline from the organiser's event
(services.sync_replies), so a reply in Outlook or Zoho counts like the app's own Accept / Send an apology. It only
goes that way: neither Graph nor Zoho lets the organiser set an attendee's reply on the attendee's behalf.

- Microsoft 365: Graph calendar event with `isOnlineMeeting` + `teamsForBusiness` gives the Teams link in one call.
  Lesson from the spike: never rewrite an online meeting's body (it kills the Teams join block); a reschedule
  changes the time only, agenda changes go out in the app's own email.
- Zoho: Zoho Calendar event with conference "zmeeting" gives the Zoho Meeting link; edits need the event's etag.
  The data centre comes back at sign-in (accounts-server); the calendar API sits on the same domain.
- No connection (or a room-only meeting): the app's own email carries an .ics invite (`ics()`), which Outlook,
  Zoho Mail and Gmail put in the calendar; the organiser types an online link in if there is one.

Each company connects its own account once in Admin › Integrations (OAuth, `oauth_url` / `finish_oauth`); only the
refresh token is stored, encrypted with a key made from SECRET_KEY (changing SECRET_KEY means connecting again).
"""
import base64
import hashlib
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import timezone as dt_timezone

from django.conf import settings
from django.utils import timezone

log = logging.getLogger("core")

MICROSOFT_SCOPES = "offline_access User.Read Calendars.ReadWrite"
# ZohoMeeting.manageOrg.READ: user.json gives the org id (zsoid) to look a meeting's join link up if the event lacks it
ZOHO_SCOPES = ("ZohoCalendar.calendar.READ,ZohoCalendar.event.ALL,ZohoMeeting.meeting.ALL,ZohoMeeting.manageOrg.READ,"
               "AaaServer.profile.READ")
ZOHO_SIGN_SCOPES = "ZohoSign.documents.ALL,ZohoSign.account.READ,AaaServer.profile.READ"
GRAPH = "https://graph.microsoft.com/v1.0"
TIMEOUT = 30


class CalendarError(Exception):
    pass


# -- secrets

def _fernet():
    from cryptography.fernet import Fernet

    key = base64.urlsafe_b64encode(hashlib.sha256(f"calendar:{settings.SECRET_KEY}".encode()).digest())
    return Fernet(key)


def encrypt(text):
    return _fernet().encrypt(text.encode()).decode()


def decrypt(token):
    from cryptography.fernet import InvalidToken

    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        raise CalendarError("The stored sign-in can't be read any more (the server key changed). "
                            "Connect the calendar again under Admin › Integrations.") from None


# -- plain HTTP (standard library, as the spikes)

def _http(method, url, *, data=None, form=None, headers=None):
    hdr = dict(headers or {})
    body = None
    if form is not None:
        body = urllib.parse.urlencode(form).encode()
        hdr["Content-Type"] = "application/x-www-form-urlencoded"
    elif data is not None:
        body = json.dumps(data).encode()
        hdr["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, method=method, headers=hdr)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        text = e.read().decode(errors="replace")[:400]
        raise CalendarError(f"{method} {url.split('?')[0]} answered {e.code}: {text}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise CalendarError(f"Could not reach {urllib.parse.urlsplit(url).netloc}: {e}") from None


# -- OAuth (connect once per company)

def redirect_uri(provider):
    """Zoho Sign uses the Zoho address too (one Zoho app, one redirect address; the signed state says which)."""
    provider = "zoho" if provider == "zoho_sign" else provider
    return f"{settings.SITE_URL.rstrip('/')}/integrations/{provider}/callback"


def configured(provider):
    if provider == "microsoft":
        return bool(settings.MICROSOFT_CLIENT_ID and settings.MICROSOFT_CLIENT_SECRET)
    return bool(settings.ZOHO_CLIENT_ID and settings.ZOHO_CLIENT_SECRET)


def oauth_url(provider, state):
    if provider == "microsoft":
        q = {"client_id": settings.MICROSOFT_CLIENT_ID, "response_type": "code", "redirect_uri": redirect_uri(provider),
             "response_mode": "query", "scope": MICROSOFT_SCOPES, "state": state, "prompt": "select_account"}
        return "https://login.microsoftonline.com/organizations/oauth2/v2.0/authorize?" + urllib.parse.urlencode(q)
    q = {"client_id": settings.ZOHO_CLIENT_ID, "response_type": "code", "redirect_uri": redirect_uri(provider),
         "scope": ZOHO_SIGN_SCOPES if provider == "zoho_sign" else ZOHO_SCOPES, "access_type": "offline", "prompt": "consent", "state": state}
    return "https://accounts.zoho.com/oauth/v2/auth?" + urllib.parse.urlencode(q)


def _zoho_host(accounts_server):
    """https://accounts.zoho.eu → "zoho.eu" (the data centre's domain; zoho.sa is Saudi Arabia, not South Africa)."""
    host = urllib.parse.urlsplit(accounts_server).netloc or accounts_server
    if not host.startswith("accounts.") or ".." in host or not host.replace(".", "").replace("-", "").isalnum():
        raise CalendarError("Zoho sent back an unexpected sign-in server.")
    return host[len("accounts."):]


def finish_oauth(provider, params):
    """Swap the code from the callback for tokens. Returns the fields for a CalendarConnection."""
    code = params.get("code")
    if not code:
        raise CalendarError(params.get("error_description") or params.get("error") or "No sign-in code came back.")
    if provider == "microsoft":
        t = _http("POST", "https://login.microsoftonline.com/organizations/oauth2/v2.0/token", form={
            "client_id": settings.MICROSOFT_CLIENT_ID, "client_secret": settings.MICROSOFT_CLIENT_SECRET,
            "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(provider),
            "scope": MICROSOFT_SCOPES})
        if "refresh_token" not in t:
            raise CalendarError(t.get("error_description") or "Microsoft gave no refresh token.")
        me = _http("GET", f"{GRAPH}/me?$select=mail,userPrincipalName",
                   headers={"Authorization": f"Bearer {t['access_token']}"})
        claims = _jwt_claims(t.get("id_token") or t["access_token"])
        return {"token": encrypt(t["refresh_token"]), "account_email": me.get("mail") or me.get("userPrincipalName", ""),
                "tenant": claims.get("tid", ""), "accounts_server": "", "api_domain": GRAPH}
    server = params.get("accounts-server") or "https://accounts.zoho.com"
    domain = _zoho_host(server)
    t = _http("POST", f"https://accounts.{domain}/oauth/v2/token", form={
        "client_id": settings.ZOHO_CLIENT_ID, "client_secret": settings.ZOHO_CLIENT_SECRET,
        "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(provider)})
    if "refresh_token" not in t:
        raise CalendarError(t.get("error") or "Zoho gave no refresh token.")
    email = ""
    try:
        info = _http("GET", f"https://accounts.{domain}/oauth/user/info",
                     headers={"Authorization": f"Zoho-oauthtoken {t['access_token']}"})
        email = info.get("Email", "")
    except CalendarError:
        pass
    return {"token": encrypt(t["refresh_token"]), "account_email": email, "tenant": "",
            "accounts_server": f"https://accounts.{domain}", "api_domain": t.get("api_domain", "")}


def _walk(value):
    """(key, value) pairs anywhere in a JSON answer."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield k, v
            yield from _walk(v)
    elif isinstance(value, list):
        for v in value:
            yield from _walk(v)


def _jwt_claims(token):
    try:
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (IndexError, ValueError):
        return {}


# -- adapters

class Adapter:
    def __init__(self, connection):
        self.conn = connection

    def create(self, meeting):
        raise NotImplementedError

    def move(self, meeting):
        raise NotImplementedError

    def cancel(self, meeting, note):
        raise NotImplementedError

    def replies(self, meeting):
        """{email (lower case): (response, when or None)} from the event's attendees, response one of
        Attendee.RESPONSES; the organiser's own row is left out."""
        raise NotImplementedError


def _attendee_emails(meeting):
    emails = []
    for a in meeting.attendees.select_related("person"):
        if a.person.email and a.person.email.lower() not in {e.lower() for e in emails}:
            emails.append(a.person.email)
    return emails


def _invite_text(meeting, link):
    return (f"{meeting.title}\n\nThe agenda, papers and tabling are in {settings.CADENCE_NAME}: {link}\n"
            "Agenda updates come by email from the app.")


class Microsoft(Adapter):
    def _token(self):
        t = _http("POST", "https://login.microsoftonline.com/organizations/oauth2/v2.0/token", form={
            "client_id": settings.MICROSOFT_CLIENT_ID, "client_secret": settings.MICROSOFT_CLIENT_SECRET,
            "grant_type": "refresh_token", "refresh_token": decrypt(self.conn.token), "scope": MICROSOFT_SCOPES})
        if "access_token" not in t:
            raise CalendarError(t.get("error_description") or "Microsoft refused the stored sign-in.")
        if t.get("refresh_token"):  # Microsoft hands out a new refresh token each time
            self.conn.token = encrypt(t["refresh_token"])
            self.conn.save(update_fields=["token"])
        return t["access_token"]

    def _call(self, method, path, body=None):
        return _http(method, GRAPH + path, data=body, headers={
            "Authorization": f"Bearer {self._token()}", "Prefer": 'outlook.timezone="UTC"'})

    @staticmethod
    def _when(dt):
        return {"dateTime": dt.astimezone(dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": "UTC"}

    def create(self, meeting, link=""):
        body = {
            "subject": meeting.title,
            "body": {"contentType": "Text", "content": _invite_text(meeting, link)},
            "start": self._when(meeting.start), "end": self._when(meeting.end),
            "location": {"displayName": meeting.location or meeting.get_venue_display()},
            "attendees": [{"emailAddress": {"address": e}, "type": "required"} for e in _attendee_emails(meeting)],
            "allowNewTimeProposals": False,
            "transactionId": f"cadence-{meeting.pk}-{meeting.created:%Y%m%d%H%M%S}",
        }
        if meeting.online and meeting.provider == "microsoft":
            body.update({"isOnlineMeeting": True, "onlineMeetingProvider": "teamsForBusiness"})
        ev = self._call("POST", "/me/events", body)
        join = (ev.get("onlineMeeting") or {}).get("joinUrl", "")
        if meeting.online and not join:
            ev = self._call("GET", f"/me/events/{ev['id']}?$select=onlineMeeting")
            join = (ev.get("onlineMeeting") or {}).get("joinUrl", "")
        return ev["id"], join

    def move(self, meeting):
        # time, place and attendees only: never the body (it holds the Teams join block)
        self._call("PATCH", f"/me/events/{meeting.calendar_event_id}", {
            "start": self._when(meeting.start), "end": self._when(meeting.end),
            "location": {"displayName": meeting.location or meeting.get_venue_display()},
            "attendees": [{"emailAddress": {"address": e}, "type": "required"} for e in _attendee_emails(meeting)]})

    def cancel(self, meeting, note):
        self._call("POST", f"/me/events/{meeting.calendar_event_id}/cancel", {"comment": note or "Cancelled."})

    # responseStatus.response: none, organizer, tentativelyAccepted, accepted, declined, notResponded
    ANSWERS = {"accepted": "accepted", "tentativelyAccepted": "tentative", "declined": "declined",
               "none": "pending", "notResponded": "pending"}

    def replies(self, meeting):
        from django.utils.dateparse import parse_datetime

        ev = self._call("GET", f"/me/events/{meeting.calendar_event_id}?$select=attendees")
        out = {}
        for a in ev.get("attendees") or []:
            email = ((a.get("emailAddress") or {}).get("address") or "").lower()
            status = a.get("status") or {}
            answer = self.ANSWERS.get(status.get("response") or "none")
            if not email or answer is None:
                continue
            when = parse_datetime(status.get("time") or "")
            if when is not None and when.tzinfo is None:
                when = when.replace(tzinfo=dt_timezone.utc)
            if when is not None and when.year < 2000:   # Graph's "never" is 0001-01-01
                when = None
            out[email] = (answer, when)
        return out


class Zoho(Adapter):
    def _domain(self):
        return _zoho_host(self.conn.accounts_server or "https://accounts.zoho.com")

    def _token(self):
        t = _http("POST", f"https://accounts.{self._domain()}/oauth/v2/token", form={
            "client_id": settings.ZOHO_CLIENT_ID, "client_secret": settings.ZOHO_CLIENT_SECRET,
            "grant_type": "refresh_token", "refresh_token": decrypt(self.conn.token)})
        if "access_token" not in t:
            raise CalendarError(t.get("error") or "Zoho refused the stored sign-in.")
        return t["access_token"]

    def _call(self, method, path, eventdata=None, headers=None):
        url = f"https://calendar.{self._domain()}/api/v1{path}"
        if eventdata is not None:
            url += "?eventdata=" + urllib.parse.quote(json.dumps(eventdata))
        return _http(method, url, headers={"Authorization": f"Zoho-oauthtoken {self._token()}", **(headers or {})})

    def _calendar(self):
        cals = self._call("GET", "/calendars").get("calendars", [])
        if not cals:
            raise CalendarError("The Zoho account has no calendar.")
        return next((c for c in cals if c.get("isdefault")), cals[0])["uid"]

    @staticmethod
    def _when(dt):
        return dt.astimezone(dt_timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    def _data(self, meeting, link=""):
        data = {"title": meeting.title,
                "dateandtime": {"start": self._when(meeting.start), "end": self._when(meeting.end),
                                "timezone": settings.TIME_ZONE},
                "location": meeting.location or meeting.get_venue_display(),
                "attendees": [{"email": e, "permission": 1, "attendance": 1} for e in _attendee_emails(meeting)],
                "notify_attendee": 2}
        if link:
            data["description"] = _invite_text(meeting, link)
        return data

    @staticmethod
    def _split(event_id):
        cal, _, uid = event_id.partition("/")
        return cal, uid

    # meet.zoho.com/lgwa-bbv-brf or meeting.zoho.com/fbpg-wej-yka (three short parts, nothing after)
    SHORT_LINK = re.compile(r"https://meet(?:ing)?\.zoho\.[a-z.]{2,12}/[a-z0-9]{3,6}(?:-[a-z0-9]{3,6}){2}(?![\w/-])")

    @staticmethod
    def _strings(value):
        if isinstance(value, dict):
            for v in value.values():
                yield from Zoho._strings(v)
        elif isinstance(value, list):
            for v in value:
                yield from Zoho._strings(v)
        elif isinstance(value, str):
            yield value

    @classmethod
    def links(cls, ev):
        """(join link, host start link, meeting key) from a Zoho Calendar event. Attendees join with Zoho Meeting's
        short link (https://meet.zoho.com/abcd-efg-hij, as in Zoho's own invite); it can't be built from the key, so it
        is taken from the event wherever Zoho puts it. The host starts with `meetingdata.meeting_link`
        (".../meeting-start?key=N"), which only works for the connected Zoho account."""
        start, key = "", ""
        for holder in ("conference_data", "app_data"):
            data = (ev.get(holder) or {}).get("meetingdata") or {}
            start = start or data.get("meeting_link") or data.get("meetinglink") or ""
            key = key or str(data.get("meeting_id") or data.get("zoho_meeting_id") or "")
        if not key and start:
            key = urllib.parse.parse_qs(urllib.parse.urlsplit(start).query).get("key", [""])[0]
        join = next((m.group(0) for text in cls._strings(ev) for m in [cls.SHORT_LINK.search(text)] if m), "")
        return join, start, key

    def _meeting_api(self, path):
        return _http("GET", f"https://meeting.{self._domain()}/api/v2{path}",
                     headers={"Authorization": f"Zoho-oauthtoken {self._token()}"})

    def _join_from_meeting(self, key):
        """Ask Zoho Meeting for the session's joinLink (needs ZohoMeeting.manageOrg.READ for the org id)."""
        try:
            zsoid = next((str(v) for k, v in _walk(self._meeting_api("/user.json")) if k.lower() == "zsoid"), "")
            if not zsoid:
                return ""
            session = self._meeting_api(f"/{zsoid}/sessions/{urllib.parse.quote(key)}.json").get("session") or {}
            return session.get("joinLink") or ""
        except CalendarError as exc:
            log.warning("Zoho Meeting join link lookup failed: %s", exc)
            return ""

    def create(self, meeting, link=""):
        cal = self._calendar()
        data = self._data(meeting, link)
        zoho_meeting = meeting.online and meeting.provider == "zoho"
        if zoho_meeting:
            data["conference"] = "zmeeting"
        ev = self._call("POST", f"/calendars/{cal}/events", data)["events"][0]
        join, start, key = self.links(ev)
        if zoho_meeting and not join:
            join, start2, key2 = self.links(self._event(cal, ev["uid"]))
            start, key = start or start2, key or key2
        if zoho_meeting and not join and key:
            join = self._join_from_meeting(key)
        self.host_link = start if zoho_meeting else ""
        return f"{cal}/{ev['uid']}", join

    def _event(self, cal, uid):
        return self._call("GET", f"/calendars/{cal}/events/{uid}")["events"][0]

    def move(self, meeting):
        # keep what the event already has (its Zoho Meeting and the description with the app link): a PUT replaces
        cal, uid = self._split(meeting.calendar_event_id)
        ev = self._event(cal, uid)
        data = self._data(meeting)
        data["etag"] = str(ev["etag"])
        if ev.get("description"):
            data["description"] = ev["description"]
        if ev.get("conference") == "zmeeting" or (meeting.online and meeting.provider == "zoho"):
            data["conference"] = "zmeeting"
        self._call("PUT", f"/calendars/{cal}/events/{uid}", data)

    def cancel(self, meeting, note):
        cal, uid = self._split(meeting.calendar_event_id)
        self._call("DELETE", f"/calendars/{cal}/events/{uid}", headers={"etag": str(self._event(cal, uid)["etag"])})

    # attendees[].status: NEEDS-ACTION, ACCEPTED, TENTATIVE, DECLINED (Zoho gives no time for a reply)
    ANSWERS = {"ACCEPTED": "accepted", "TENTATIVE": "tentative", "DECLINED": "declined", "NEEDS-ACTION": "pending"}

    def replies(self, meeting):
        cal, uid = self._split(meeting.calendar_event_id)
        ev = self._event(cal, uid)
        organiser = (ev.get("organizer") or "").lower()
        out = {}
        for a in ev.get("attendees") or []:
            email = (a.get("email") or "").lower()
            answer = self.ANSWERS.get(str(a.get("status") or "NEEDS-ACTION").upper())
            if email and answer and email != organiser:
                out[email] = (answer, None)
        return out


ADAPTERS = {"microsoft": Microsoft, "zoho": Zoho}


def connection_for(meeting):
    """The company's connection to use for this meeting: the one matching its online venue; for a room meeting any
    connection the company has (Microsoft first). None = invites by email with an .ics only."""
    from cadence.models import CalendarConnection

    company = meeting.node.company
    conns = {c.provider: c for c in CalendarConnection.objects.filter(company=company)}
    if meeting.provider:
        return conns.get(meeting.provider)
    if meeting.venue == meeting.ROOM:
        return conns.get("microsoft") or conns.get("zoho")
    return None


def adapter_for(meeting):
    conn = connection_for(meeting)
    if conn is None or not configured(conn.provider):
        return None
    return ADAPTERS[conn.provider](conn)


# -- .ics for email invites (no connection)

def _esc(text):
    return (text or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _fold(line):
    out, raw = [], line.encode()
    while len(raw) > 74:
        cut = 74
        while cut > 0 and (raw[cut] & 0xC0) == 0x80:   # don't split a UTF-8 character
            cut -= 1
        out.append(raw[:cut].decode())
        raw = b" " + raw[cut:]
    out.append(raw.decode())
    return "\r\n".join(out)


def uid_of(meeting, schema):
    return f"meeting-{meeting.pk}-{schema}@{settings.SITE_URL.split('//')[-1].split('/')[0].split(':')[0] or 'cadence'}"


def ics(meeting, schema, link, method="REQUEST"):
    """An iCalendar invite (or cancellation with method CANCEL). SEQUENCE goes up with every change."""
    fmt = "%Y%m%dT%H%M%SZ"
    organiser = meeting.organiser or meeting.chair
    lines = ["BEGIN:VCALENDAR", "PRODID:-//Performance Insight//Cadence Insight//EN", "VERSION:2.0",
             f"METHOD:{method}", "CALSCALE:GREGORIAN", "BEGIN:VEVENT",
             f"UID:{uid_of(meeting, schema)}", f"SEQUENCE:{meeting.ics_sequence}",
             f"DTSTAMP:{timezone.now().astimezone(dt_timezone.utc).strftime(fmt)}",
             f"DTSTART:{meeting.start.astimezone(dt_timezone.utc).strftime(fmt)}",
             f"DTEND:{meeting.end.astimezone(dt_timezone.utc).strftime(fmt)}",
             f"SUMMARY:{_esc(meeting.title)}",
             f"LOCATION:{_esc(meeting.location or meeting.get_venue_display())}",
             f"DESCRIPTION:{_esc(_invite_text(meeting, link) + (chr(10) + 'Online: ' + meeting.online_link if meeting.online_link else ''))}",
             f"URL:{link}", "STATUS:" + ("CANCELLED" if method == "CANCEL" else "CONFIRMED")]
    if organiser and organiser.email:
        lines.append(f"ORGANIZER;CN={_esc(organiser.name)}:mailto:{organiser.email}")
    for a in meeting.attendees.select_related("person"):
        if a.person.email:
            lines.append(f"ATTENDEE;CN={_esc(a.person.name)};ROLE=REQ-PARTICIPANT;PARTSTAT=NEEDS-ACTION;RSVP=FALSE:"
                         f"mailto:{a.person.email}")
    lines += ["END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(_fold(x) for x in lines) + "\r\n"
