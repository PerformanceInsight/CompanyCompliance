"""The registers (design: Register and register entry, Party and ownership link), each "as at" any day.

- Directors register: entries with appointed / ceased dates; an entry whose appointing resolution is not signed yet
  is pending (shown apart, not on the register).
- Securities register: share transactions (issue, transfer, buy-back or cancellation); holdings on a day are the sum
  up to that day. A transaction may never take a holding below zero, on its day or later, nor issue more than the
  class's authorised shares.
- Ownership: an account company's owners come from its securities register (voting classes); any other party's
  from ownership links (dated, with a percentage). Effective ownership of a natural person = for every path up to
  them, multiply the percentages along it, then add up the paths (design). Beneficial owners = natural persons at or
  above the rule `beneficial_ownership_percent` (5% in the South Africa pack).
- Mandates register: bank mandates, delegations of authority and powers of attorney, each in force from a day until
  it ends, with dated holders (signing groups optional). A mandate or holder whose resolution is not signed yet is
  pending: shown apart, not on the register.
"""
from collections import defaultdict
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q

from compliance.models import (DirectorEntry, Mandate, MandateHolder, OwnershipLink, Party, ShareClass,
                               ShareTransaction)
from org import rules

HUNDRED = Decimal(100)


# ---------------------------------------------------------------- parties

def party_for_company(company):
    """The account company as a party (made the first time it is needed)."""
    party = Party.objects.filter(company=company).first()
    if party is None:
        profile = getattr(company, "profile", None)
        party = Party.objects.create(kind=Party.COMPANY, company=company,
                                     name=(profile.registered_name if profile and profile.registered_name
                                           else company.name),
                                     id_number=profile.registration_number if profile else "")
    return party


def check_party(party):
    if party.company_id and party.kind != Party.COMPANY:
        raise ValidationError({"kind": "A party linked to one of your companies is a company."})
    if party.person_id and party.kind != Party.NATURAL:
        raise ValidationError({"kind": "A party linked to a person is a natural person."})


# ---------------------------------------------------------------- directors

def directors(company, at, include_ended=False):
    """(current, pending) entries as at a day. With include_ended, every entry ever (the full history)."""
    qs = DirectorEntry.objects.filter(company=company).select_related("party", "resolution")
    if include_ended:
        return list(qs), []
    current, pending = [], []
    for e in qs.filter(appointed__lte=at).filter(Q(ceased__isnull=True) | Q(ceased__gt=at)):
        (pending if e.pending else current).append(e)
    current.sort(key=lambda e: (e.role != DirectorEntry.DIRECTOR, e.party.name.lower()))
    for e in qs.filter(appointed__gt=at, resolution__isnull=False):
        if e.pending:
            pending.append(e)
    return current, pending


def check_director(entry):
    errors = {}
    if entry.party_id and entry.party.kind != Party.NATURAL:
        errors["party"] = "Directors and officers are natural persons."
    if entry.ceased and entry.ceased < entry.appointed:
        errors["ceased"] = "Ceased can't be before appointed."
    if entry.resolution_id and entry.resolution.company_id != entry.company_id:
        errors["resolution"] = "Choose a resolution of this company."
    if entry.party_id and entry.appointed:
        overlap = DirectorEntry.objects.filter(company=entry.company, party=entry.party, role=entry.role).exclude(
            pk=entry.pk).filter(Q(ceased__isnull=True) | Q(ceased__gt=entry.appointed))
        if entry.ceased:
            overlap = overlap.filter(appointed__lt=entry.ceased)
        if overlap.exists():
            errors["appointed"] = "This person already holds this role then. End the other entry first."
    if errors:
        raise ValidationError(errors)


# ---------------------------------------------------------------- securities
#
# Every issue and transfer is approved by a resolution (the screens ask for one, unless the entry comes from the
# company's earlier records). Until that resolution is signed the entry is pending: not in the holdings, the issued
# total or the register. A pending entry still reserves its shares (no double sale, no issuing past the authorised
# number); once its resolution fails, lapses or is withdrawn it is void.

def effective(qs):
    """Entries in force: no resolution, or a signed one."""
    return qs.filter(Q(resolution__isnull=True) | Q(resolution__status="signed"))


def pending_transactions(company):
    from compliance.models import VOID_RESOLUTION

    return ShareTransaction.objects.filter(company=company, resolution__isnull=False).exclude(
        resolution__status="signed").exclude(resolution__status__in=VOID_RESOLUTION).select_related(
        "share_class", "from_party", "to_party", "resolution").order_by("date", "id")

def holdings(company, at, share_class=None):
    """{(party_id, class_id): shares} as at a day (only holdings above zero)."""
    qs = effective(ShareTransaction.objects.filter(company=company, date__lte=at))
    if share_class is not None:
        qs = qs.filter(share_class=share_class)
    out = defaultdict(int)
    for t in qs:
        if t.to_party_id:
            out[(t.to_party_id, t.share_class_id)] += t.shares
        if t.from_party_id:
            out[(t.from_party_id, t.share_class_id)] -= t.shares
    return {k: v for k, v in out.items() if v}


def issued(company, at, share_class=None):
    qs = effective(ShareTransaction.objects.filter(company=company, date__lte=at))
    if share_class is not None:
        qs = qs.filter(share_class=share_class)
    total = 0
    for t in qs:
        if t.kind == ShareTransaction.ISSUE:
            total += t.shares
        elif t.kind == ShareTransaction.CANCEL:
            total -= t.shares
    return total


def holders(company, at):
    """Rows for the register as at a day: party, class, shares, % of the class, % of the voting shares."""
    held = holdings(company, at)
    parties = Party.objects.in_bulk({p for p, _ in held})
    classes = ShareClass.objects.in_bulk({c for _, c in held})
    per_class = defaultdict(int)
    for (p, c), n in held.items():
        per_class[c] += n
    voting_total = sum(n for (p, c), n in held.items() if classes[c].voting)
    rows = []
    for (p, c), n in held.items():
        rows.append({"party": parties[p], "share_class": classes[c], "shares": n,
                     "class_percent": Decimal(n) * HUNDRED / per_class[c] if per_class[c] else Decimal(0),
                     "percent": (Decimal(n) * HUNDRED / voting_total) if classes[c].voting and voting_total
                     else None,
                     "since": effective(ShareTransaction.objects.filter(
                         company=company, to_party_id=p, share_class_id=c, date__lte=at)).order_by("-date").values_list(
                         "date", flat=True).first(),
                     "certificates": ", ".join(x for x in effective(ShareTransaction.objects.filter(
                         company=company, to_party_id=p, share_class_id=c, date__lte=at)).exclude(certificate="")
                         .values_list("certificate", flat=True))})
    return sorted(rows, key=lambda r: (-r["shares"], r["party"].name.lower()))


def check_transaction(t):
    errors = {}
    if t.share_class_id and t.share_class.company_id != t.company_id:
        errors["share_class"] = "Choose a share class of this company."
    if t.kind == ShareTransaction.ISSUE:
        if not t.to_party_id:
            errors["to_party"] = "Who are the shares issued to?"
        t.from_party = None
    elif t.kind == ShareTransaction.TRANSFER:
        if not t.from_party_id or not t.to_party_id:
            errors["to_party"] = "A transfer is from one party to another."
        elif t.from_party_id == t.to_party_id:
            errors["to_party"] = "Choose another party."
    else:
        if not t.from_party_id:
            errors["from_party"] = "Whose shares are bought back or cancelled?"
        t.to_party = None
    if t.resolution_id and t.resolution.company_id != t.company_id:
        errors["resolution"] = "Choose a resolution of this company."
    if t.resolution_id and t.resolution.status in ("withdrawn", "failed", "lapsed"):
        errors["resolution"] = "This resolution did not pass."
    if t.to_party_id and t.to_party.company_id == t.company_id:
        errors["to_party"] = "A company can't hold its own shares here: record a buy-back instead."
    if errors:
        raise ValidationError(errors)
    # nothing may take a holding below zero, on this day or later, or exceed the authorised shares
    from compliance.models import VOID_RESOLUTION

    others = list(ShareTransaction.objects.filter(company=t.company, share_class=t.share_class).exclude(pk=t.pk)
                  .exclude(resolution__status__in=VOID_RESOLUTION))
    timeline = sorted(others + [t], key=lambda x: (x.date, x.pk or 10 ** 12))
    held, total = defaultdict(int), 0
    for x in timeline:
        if x.to_party_id:
            held[x.to_party_id] += x.shares
        if x.from_party_id:
            held[x.from_party_id] -= x.shares
            if held[x.from_party_id] < 0:
                raise ValidationError({"shares": f"{x.from_party} would hold fewer than 0 shares on "
                                                 f"{x.date:%-d %b %Y}."})
        total += x.shares if x.kind == ShareTransaction.ISSUE else -x.shares if x.kind == ShareTransaction.CANCEL \
            else 0
        if t.share_class.authorised is not None and total > t.share_class.authorised:
            raise ValidationError({"shares": f"More than the {t.share_class.authorised} authorised shares of "
                                             f"{t.share_class} would be issued."})


def approval_title(t):
    what = f"{t.shares:,} {t.share_class}"
    if t.kind == ShareTransaction.ISSUE:
        return f"Issue of {what} to {t.to_party}"
    if t.kind == ShareTransaction.TRANSFER:
        return f"Approval of the transfer of {what} from {t.from_party} to {t.to_party}"
    return f"Buy-back or cancellation of {what} held by {t.from_party}"


def approval_wording(t):
    price = f" for a consideration of R{t.consideration:,.2f}" if t.consideration is not None else ""
    day = f"{t.date:%-d %B %Y}"
    if t.kind == ShareTransaction.ISSUE:
        return (f"RESOLVED THAT the company issue {t.shares:,} {t.share_class} to {t.to_party}{price}, with effect "
                f"from {day}, within the authorised shares of the Memorandum of Incorporation, and that a share "
                f"certificate be issued to {t.to_party}.")
    if t.kind == ShareTransaction.TRANSFER:
        return (f"RESOLVED THAT the transfer of {t.shares:,} {t.share_class} from {t.from_party} to {t.to_party}"
                f"{price}, with effect from {day}, be approved and registered, that the certificate of "
                f"{t.from_party} be cancelled and that new certificates be issued.")
    return (f"RESOLVED THAT the company buy back or cancel {t.shares:,} {t.share_class} held by {t.from_party}"
            f"{price}, with effect from {day}, and that the certificate concerned be cancelled.")


def draft_resolution(t, person=None):
    """A written board resolution approving the entry (cadence.resolutions), for the secretary to circulate."""
    from cadence import resolutions
    from cadence.models import MeetingType

    board = MeetingType.objects.filter(company=t.company, body=MeetingType.BOARD).order_by("id").first()
    if board is None:
        raise ValidationError("This company has no board meeting type for the resolution (Admin › Meeting Types).")
    return resolutions.new(company=t.company, meeting_type=board, kind="ordinary", title=approval_title(t),
                           wording=approval_wording(t), person=person)


@transaction.atomic
def record(t, user=None):
    check_transaction(t)
    if not t.pk:
        t.created_by = user
    t.save()
    return t


# ---------------------------------------------------------------- ownership

def check_link(link):
    errors = {}
    if link.owned_id and link.owned.company_id:
        errors["owned"] = "Your own companies' owners come from their securities register."
    if link.owner_id and link.owner_id == link.owned_id:
        errors["owner"] = "A party can't own itself."
    if link.percent is not None and not (0 < link.percent <= 100):
        errors["percent"] = "Between 0 and 100."
    if link.valid_to and link.valid_from and link.valid_to < link.valid_from:
        errors["valid_to"] = "Can't end before it starts."
    if errors:
        raise ValidationError(errors)


def owners_of(party, at):
    """[(owner party, percent, basis)] of a party as at a day."""
    if party.company_id:
        rows = holders(party.company, at)
        out = defaultdict(Decimal)
        for r in rows:
            if r["percent"] is not None:
                out[r["party"].pk] += r["percent"]
        parties = Party.objects.in_bulk(out.keys())
        return [(parties[k], v, "Shareholder") for k, v in sorted(out.items(), key=lambda x: -x[1])]
    links = (OwnershipLink.objects.filter(owned=party, valid_from__lte=at)
             .filter(Q(valid_to__isnull=True) | Q(valid_to__gt=at)).select_related("owner"))
    return [(l.owner, l.percent, l.basis) for l in links]


def tree(party, at, _seen=None, _factor=HUNDRED):
    """The ownership tree above a party: {"party", "percent" (direct), "effective" (of the root), "basis",
    "owners": [...] }. A loop (A owns B owns A) stops at the second visit."""
    seen = (_seen or set()) | {party.pk}
    node = {"party": party, "owners": [], "loop": False}
    for owner, pct, basis in owners_of(party, at):
        effective = _factor * pct / HUNDRED
        if owner.pk in seen:
            node["owners"].append({"party": owner, "percent": pct, "effective": effective, "basis": basis,
                                   "owners": [], "loop": True})
            continue
        child = tree(owner, at, seen, effective)
        child.update({"percent": pct, "effective": effective, "basis": basis})
        node["owners"].append(child)
    return node


def effective_owners(company, at):
    """{party: effective %} of the natural persons above a company (all paths added up), largest first."""
    totals = defaultdict(Decimal)
    parties = {}

    def walk(node):
        for o in node["owners"]:
            if o["party"].is_natural:
                totals[o["party"].pk] += o["effective"]
                parties[o["party"].pk] = o["party"]
            elif not o["loop"]:
                walk(o)
    walk(tree(party_for_company(company), at))
    return sorted(((parties[k], v) for k, v in totals.items()), key=lambda x: (-x[1], x[0].name.lower()))


def threshold(company):
    return Decimal(str(rules.value("beneficial_ownership_percent", company)))


def beneficial_owners(company, at):
    """[(party, effective %, paths)] at or above the threshold. `paths` explains each, e.g.
    "100% of Kruger Family Trust, which holds 60% of Simpology (Pty) Ltd"."""
    limit = threshold(company)
    root = tree(party_for_company(company), at)
    paths = defaultdict(list)

    def walk(node, trail):
        for o in node["owners"]:
            step = f"{_pct(o['percent'])} of {node['party'].name}"
            if o["party"].is_natural:
                paths[o["party"].pk].append(", which holds ".join([step, *trail]))
            elif not o["loop"]:
                walk(o, [step, *trail])
    walk(root, [])
    return [(p, pct, paths[p.pk]) for p, pct in effective_owners(company, at) if pct >= limit]


def _pct(value):
    value = Decimal(value).quantize(Decimal("0.01"))
    return f"{value.normalize():f}%"


def pct(value):
    return _pct(value) if value is not None else "–"


# ---------------------------------------------------------------- mandates

def _on(qs, start, end, at):
    return qs.filter(**{f"{start}__lte": at}).filter(Q(**{f"{end}__isnull": True}) | Q(**{f"{end}__gt": at}))


def mandates(company, at):
    """(in_force, pending) as at a day. Each mandate in force has `.current` (holders on the day, not pending) and
    `.pending_holders`. Pending = a mandate whose resolution is not signed yet (in force on the day or later)."""
    qs = Mandate.objects.filter(company=company).select_related("resolution")
    in_force, pending = [], []
    for m in _on(qs, "granted", "revoked", at):
        (pending if m.pending else in_force).append(m)
    for m in qs.filter(granted__gt=at, resolution__isnull=False):
        if m.pending:
            pending.append(m)
    for m in in_force:
        holders = MandateHolder.objects.filter(mandate=m).select_related("party", "resolution")
        m.current = sorted((h for h in _on(holders, "added", "removed", at) if not h.pending),
                           key=lambda h: (h.group, h.party.name.lower()))
        m.pending_holders = [h for h in holders.filter(Q(removed__isnull=True) | Q(removed__gt=at)) if h.pending]
    return in_force, pending


def check_mandate(m):
    errors = {}
    if m.revoked and m.granted and m.revoked < m.granted:
        errors["revoked"] = "Ended can't be before in force from."
    if m.limit is not None and m.limit < 0:
        errors["limit"] = "The limit can't be below zero."
    if m.rule == Mandate.GROUPS and not m.rule_note.strip():
        errors["rule_note"] = "Describe the signing groups."
    if m.resolution_id and m.resolution.company_id != m.company_id:
        errors["resolution"] = "Choose a resolution of this company."
    if m.pk and m.granted:
        early = m.holders.filter(added__lt=m.granted).first()
        if early:
            errors["granted"] = f"{early.party} holds it from {early.added:%-d %b %Y}: change that first."
    if errors:
        raise ValidationError(errors)


def check_holder(h):
    errors = {}
    m = h.mandate
    if h.party_id and h.party.kind != Party.NATURAL:
        errors["party"] = "Holders are natural persons."
    if h.added and h.added < m.granted:
        errors["added"] = f"The mandate is in force from {m.granted:%-d %b %Y}."
    if h.added and m.revoked and h.added >= m.revoked:
        errors["added"] = f"The mandate ended on {m.revoked:%-d %b %Y}."
    if h.removed and h.added and h.removed < h.added:
        errors["removed"] = "Until can't be before from."
    if h.resolution_id and h.resolution.company_id != m.company_id:
        errors["resolution"] = "Choose a resolution of this company."
    if h.party_id and h.added and "added" not in errors:
        overlap = MandateHolder.objects.filter(mandate=m, party=h.party).exclude(pk=h.pk).filter(
            Q(removed__isnull=True) | Q(removed__gt=h.added))
        if h.removed:
            overlap = overlap.filter(added__lt=h.removed)
        if overlap.exists():
            errors["party"] = "This person already holds this mandate then. End the other entry first."
    if errors:
        raise ValidationError(errors)


def end_mandate(m, day, reason=""):
    """End a mandate and every holder still on it (they are kept as history)."""
    with transaction.atomic():
        m.revoked, m.ended_reason = day, reason.strip()[:200]
        check_mandate(m)
        m.save(update_fields=["revoked", "ended_reason"])
        for h in m.holders.filter(Q(removed__isnull=True) | Q(removed__gt=day)):
            h.removed = max(day, h.added)
            h.save(update_fields=["removed"])
