"""Meeting metrics (design: Dashboards; prototype: Reports › Insights, Attendance and Punctuality).

Everything is worked out from what the meetings already store; nothing is kept for the dashboards.

- Scope: the meetings the user may see (`access.visible_meetings`) at the level chosen and below, optionally one
  meeting type. A meeting counts in the month it started (`actual_start`, local time).
- Held = closed. Adjourned meetings are counted apart (they have no man-hours or cost).
- People = different people present or late in the meetings held. Man-hours and cost = what `services.close`
  stored (attended minutes × the rate at the close). Cost only for users with `org.view_rates`.
- Days open = actions, risks and issues of the meetings in scope that were closed in the period: days from being
  recorded to being closed. Open items show their age now. Overdue = open with a due date before today.
- Overrun = actual minutes (start to close) minus the slot booked.
- Attendance and punctuality: from roll call. Invited = on the attendee list of a held or adjourned meeting that
  had a roll call; Present, Late (with minutes late), Apology, Absent.
"""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from django.utils import timezone

from cadence import access
from cadence.models import Attendee, Item, Meeting, MeetingType

PERIODS = [("6", "Last 6 months"), ("12", "Last 12 months"), ("year", "This year")]
MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
TRACKED = [Item.ACTION, Item.RISK, Item.ISSUE]   # items with a due or review date: days open and overdue


def _month_back(d, n):
    m = d.year * 12 + d.month - 1 - n
    return date(m // 12, m % 12 + 1, 1)


@dataclass
class Period:
    key: str
    start: date          # first day
    end: date            # last day (today)
    months: list         # [date(first of month)]
    before_start: date   # the period before, of the same length, for comparisons
    before_end: date

    @property
    def label(self):
        return dict(PERIODS)[self.key]


def period(key, day=None):
    day = day or timezone.localdate()
    if key not in dict(PERIODS):
        key = "6"
    if key == "year":
        start = date(day.year, 1, 1)
        n = day.month
    else:
        n = int(key)
        start = _month_back(day, n - 1)
    months = [_month_back(day, i) for i in range(n - 1, -1, -1)]
    before_start = _month_back(start, n)
    before_end = before_start + (day - start)
    return Period(key, start, day, months, before_start, before_end)


def _local_day(dt):
    return timezone.localtime(dt).date()


def scope(user, node=None, meeting_type=None):
    qs = access.visible_meetings(user)
    if node is not None:
        qs = qs.filter(node__path__startswith=node.path)
    if meeting_type is not None:
        qs = qs.filter(meeting_type=meeting_type)
    return qs


def _between(qs, start, end):
    """Meetings that started between two days (inclusive, local time)."""
    tz = timezone.get_current_timezone()
    from datetime import datetime, time

    lo = timezone.make_aware(datetime.combine(start, time.min), tz)
    hi = timezone.make_aware(datetime.combine(end + timedelta(days=1), time.min), tz)
    return qs.filter(actual_start__gte=lo, actual_start__lt=hi)


def _change(now, before):
    """'12% lower' / '5% higher' / 'same' / '' (no figure for the period before)."""
    if not before:
        return ""
    pct = round((float(now) - float(before)) / float(before) * 100)
    if pct == 0:
        return "the same as the period before"
    return f"{abs(pct)}% {'lower' if pct < 0 else 'higher'} than the period before"


def _sums(meetings):
    held = [m for m in meetings if m.status == Meeting.CLOSED]
    people = set(Attendee.objects.filter(meeting__in=[m.pk for m in held],
                                         attendance__in=[Attendee.PRESENT, Attendee.LATE])
                 .values_list("person_id", flat=True))
    return {"held": len(held), "people": len(people),
            "man_minutes": sum(m.man_minutes or 0 for m in held),
            "cost": sum((m.cost or Decimal(0) for m in held), Decimal(0))}


def _days_open(items):
    days = [(_local_day(i.closed_at) - _local_day(i.created)).days for i in items]
    return round(sum(days) / len(days), 1) if days else None


def overview(user, node=None, meeting_type=None, key="6", day=None, rates=False):
    """The Insights page: headline figures, per month, per meeting type and the biggest levers."""
    day = day or timezone.localdate()
    p = period(key, day)
    base = scope(user, node, meeting_type)
    now = list(_between(base, p.start, p.end).filter(status__in=[Meeting.CLOSED, Meeting.ADJOURNED])
               .select_related("meeting_type"))
    before = list(_between(base, p.before_start, p.before_end).filter(status=Meeting.CLOSED))
    s_now, s_before = _sums(now), _sums(before)
    adjourned = sum(1 for m in now if m.status == Meeting.ADJOURNED)
    inquorate = sum(1 for m in now if m.status == Meeting.CLOSED and m.inquorate)

    items = Item.objects.filter(home_meeting__in=base, kind__in=TRACKED).exclude(status=Item.DISMISSED)
    closed_items = [i for i in items.filter(closed_at__isnull=False) if p.start <= _local_day(i.closed_at) <= p.end]
    open_items = list(items.exclude(status__in=Item.FINISHED).exclude(status=Item.TABLED))
    overdue = [i for i in open_items if i.due_date and i.due_date < day]
    open_age = [(day - _local_day(i.created)).days for i in open_items]
    before_closed = [i for i in items.filter(closed_at__isnull=False)
                     if p.before_start <= _local_day(i.closed_at) <= p.before_end]

    months = []
    for first in p.months:
        last = _month_back(first, -1) - timedelta(days=1)
        ms = [m for m in now if m.status == Meeting.CLOSED and first <= _local_day(m.actual_start) <= last]
        closed_here = [i for i in closed_items if first <= _local_day(i.closed_at) <= last]
        months.append({"label": MONTH_NAMES[first.month - 1], "month": first, "meetings": len(ms),
                       "man_hours": round(sum(m.man_minutes or 0 for m in ms) / 60, 1),
                       "cost": sum((m.cost or Decimal(0) for m in ms), Decimal(0)),
                       "days_open": _days_open(closed_here), "closed_items": len(closed_here)})

    return {
        "period": p, "rates": rates,
        "held": s_now["held"], "adjourned": adjourned, "inquorate": inquorate,
        "people": s_now["people"], "people_change": _people_change(s_now["people"], s_before["people"]),
        "man_hours": round(s_now["man_minutes"] / 60, 1),
        "man_hours_change": _change(s_now["man_minutes"], s_before["man_minutes"]),
        "cost": s_now["cost"] if rates else None,
        "cost_change": _change(s_now["cost"], s_before["cost"]) if rates else "",
        "days_open": _days_open(closed_items), "closed_items": len(closed_items),
        "days_open_before": _days_open(before_closed),
        "open_items": len(open_items), "open_age": round(sum(open_age) / len(open_age)) if open_age else None,
        "overdue": len(overdue),
        "months": months, "by_type": by_type(now, rates), "levers": levers(user, node, meeting_type, now, day, rates),
    }


def _people_change(now, before):
    if not before:
        return ""
    diff = now - before
    if diff == 0:
        return "the same as the period before"
    return f"{abs(diff)} {'fewer' if diff < 0 else 'more'} than the period before"


def _actual_minutes(m):
    if m.actual_start and m.actual_end:
        return int((m.actual_end - m.actual_start).total_seconds() // 60)
    return None


def by_type(meetings, rates=False):
    """Per meeting type: meetings held, average people present, average man-hours, cost per meeting, overrun."""
    groups = defaultdict(list)
    for m in meetings:
        if m.status == Meeting.CLOSED:
            groups[m.meeting_type].append(m)
    present = defaultdict(int)
    for mid in Attendee.objects.filter(meeting__in=[m.pk for ms in groups.values() for m in ms],
                                       attendance__in=[Attendee.PRESENT, Attendee.LATE]).values_list("meeting_id",
                                                                                                     flat=True):
        present[mid] += 1
    rows = []
    for mtype, ms in groups.items():
        n = len(ms)
        over = [(_actual_minutes(m) or 0) - m.slot_minutes for m in ms]
        rows.append({"type": mtype, "meetings": n,
                     "avg_people": round(sum(present[m.pk] for m in ms) / n, 1),
                     "avg_man_hours": round(sum(m.man_minutes or 0 for m in ms) / 60 / n, 1),
                     "cost_per_meeting": (sum((m.cost or Decimal(0) for m in ms), Decimal(0)) / n).quantize(
                         Decimal("1")) if rates else None,
                     "overrun": round(sum(over) / n), "ran_over": sum(1 for o in over if o > 0)})
        o = rows[-1]["overrun"]
        rows[-1]["overrun_text"] = f"+{o} min" if o > 0 else (f"−{-o} min" if o < 0 else "on time")
    return sorted(rows, key=lambda r: (-(r["cost_per_meeting"] or 0), -r["avg_man_hours"], r["type"].name.lower()))


LEVER_OVERRUN_MINUTES = 5   # a type that runs this much over on average is worth a look
RARE_MEETINGS = 3           # people with no items in this many meetings in a row of a type


def levers(user, node, meeting_type, meetings, day, rates):
    """What would cut meeting time or cost most: types that run over, attendees who are rarely needed, coming
    meetings above their size limit."""
    out = []
    for row in by_type(meetings, rates):
        if row["meetings"] >= 2 and row["overrun"] >= LEVER_OVERRUN_MINUTES:
            ms = [m for m in meetings if m.meeting_type_id == row["type"].pk and m.status == Meeting.CLOSED]
            text = f"{row['ran_over']} of {row['meetings']} meetings ran over."
            if rates:
                mins = sum(_actual_minutes(m) or 0 for m in ms)
                cost = sum((m.cost or Decimal(0) for m in ms), Decimal(0))
                if mins:
                    per = (cost / mins * row["overrun"]).quantize(Decimal("1"))
                    text += f" Cost of the overrun: R {per:,} a meeting.".replace(",", " ")
            out.append({"title": f"{row['type'].name} runs over by {row['overrun']} minutes on average",
                        "text": text, "weight": row["overrun"]})
    out += _rarely_needed(meetings)
    upcoming = scope(user, node, meeting_type).filter(
        start__gte=timezone.now(), start__lte=timezone.now() + timedelta(days=60)).exclude(
        status__in=[Meeting.CANCELLED, Meeting.CLOSED, Meeting.ADJOURNED])
    for m in upcoming:
        limit = m.rule("notify_over") or m.meeting_type.notify_over
        n = m.attendees.count()
        if limit and n > limit:
            out.append({"title": f"{m.title} is above the size limit",
                        "text": f"{n} attendees (limit {limit}), {m.start:%-d %b %Y}.", "weight": n - limit,
                        "meeting": m})
    return sorted(out, key=lambda x: -x["weight"])


def _rarely_needed(meetings):
    out = []
    by = defaultdict(list)
    for m in meetings:
        if m.status == Meeting.CLOSED:
            by[m.meeting_type].append(m)
    for mtype, ms in by.items():
        last = sorted(ms, key=lambda m: m.actual_start)[-5:]
        if len(last) < RARE_MEETINGS:
            continue
        ids = [m.pk for m in last]
        roles = {pid for m in last for pid in (m.chair_id, m.secretary_id, m.organiser_id, m.owner_id) if pid}
        with_items = set(Item.objects.filter(home_meeting__in=ids, responsible__isnull=False)
                         .values_list("responsible_id", flat=True))
        seen = defaultdict(int)
        for a in Attendee.objects.filter(meeting__in=ids, attendance__in=[Attendee.PRESENT, Attendee.LATE],
                                         key=False).select_related("person"):
            seen[a.person] += 1
        rare = sorted((p for p, n in seen.items() if n >= RARE_MEETINGS and p.pk not in with_items
                       and p.pk not in roles), key=lambda p: p.name.lower())
        if rare:
            names = ", ".join(p.name for p in rare[:4]) + (" and others" if len(rare) > 4 else "")
            out.append({"title": f"{len(rare)} {mtype.name} attendee{'s are' if len(rare) > 1 else ' is'} "
                                 f"rarely needed",
                        "text": f"{names}: no actions or other items in the last {len(last)} meetings.",
                        "weight": len(rare) * 3})
    return out


def attendance(user, node=None, meeting_type=None, key="6", day=None):
    """Per person, from roll call: invited, present, late, average minutes late, apologies, absent."""
    p = period(key, day)
    ms = _between(scope(user, node, meeting_type), p.start, p.end).filter(
        status__in=[Meeting.CLOSED, Meeting.ADJOURNED], roll_call_done__isnull=False)
    rows = defaultdict(lambda: {"invited": 0, "present": 0, "late": 0, "late_minutes": 0, "apology": 0,
                                "absent": 0})
    people = {}
    for a in Attendee.objects.filter(meeting__in=ms).select_related("person"):
        r = rows[a.person_id]
        people[a.person_id] = a.person
        r["invited"] += 1
        if a.attendance == Attendee.PRESENT:
            r["present"] += 1
        elif a.attendance == Attendee.LATE:
            r["present"] += 1
            r["late"] += 1
            r["late_minutes"] += a.minutes_late
        elif a.attendance == Attendee.APOLOGY:
            r["apology"] += 1
        else:
            r["absent"] += 1
    out = []
    for pid, r in rows.items():
        r["person"] = people[pid]
        r["avg_late"] = round(r["late_minutes"] / r["late"]) if r["late"] else None
        r["missed"] = r["late"] + r["absent"]
        r["flag"] = r["invited"] >= 2 and r["missed"] * 2 >= r["invited"] and r["missed"] > 0
        out.append(r)
    out.sort(key=lambda r: (-r["missed"], -r["apology"], r["person"].name.lower()))
    return {"period": p, "rows": out, "meetings": ms.count()}


def meeting_types(node):
    """Meeting types for the filter: those of the level's company (all companies when no level)."""
    qs = MeetingType.objects.filter(active=True)
    if node is not None and node.company is not None:
        qs = qs.filter(company=node.company)
    return qs.order_by("name")
