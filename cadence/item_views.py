"""Actions & Risks: one register of actions, risks, issues and decisions across the meetings a person may see, and
the item page where the responsible person (or whoever runs its meeting) updates it."""
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from cadence import access, services
from cadence.forms import ItemUpdateForm
from cadence.models import Item, MeetingSeries
from cadence.views import _errors, module_view


def visible_items(user):
    meetings = access.visible_meetings(user)
    me = access.person_of(user)
    q = Q(home_meeting__in=meetings) | Q(shares__series__meetings__in=meetings, shares__active=True)
    if me:
        q |= Q(responsible=me)
    return Item.objects.filter(q).distinct()


@module_view
def items(request):
    qs = visible_items(request.user).exclude(status=Item.DISMISSED).select_related(
        "responsible", "home_meeting").prefetch_related("topics")
    me = access.person_of(request.user)
    show = request.GET.get("show", "mine" if me else "open")
    kind = request.GET.get("kind", "")
    if kind in dict(Item.KINDS):
        qs = qs.filter(kind=kind)
    if show == "mine" and me:
        qs = qs.filter(responsible=me).exclude(status__in=Item.FINISHED)
    elif show == "open":
        qs = qs.exclude(status__in=Item.FINISHED)
    elif show == "overdue":
        qs = qs.exclude(status__in=Item.FINISHED).filter(due_date__lt=timezone.localdate())
    node = request.org_node
    if node is not None and show != "mine":
        qs = qs.filter(home_meeting__node__path__startswith=node.path)
    qs = qs.order_by("due_date", "kind", "number")
    return render(request, "cadence/items.html", {"items": qs, "show": show, "kind": kind, "kinds": Item.KINDS,
                                                  "today": timezone.localdate()})


@module_view
def item(request, pk):
    it = get_object_or_404(visible_items(request.user).select_related("home_meeting", "responsible"), pk=pk)
    can_update = access.can_update_item(request.user, it)
    can_reassign = access.can_run(request.user, it.home_meeting)
    form = ItemUpdateForm(request.POST or None, item=it, can_reassign=can_reassign)
    if request.method == "POST":
        if request.POST.get("share") and can_reassign:
            series = get_object_or_404(MeetingSeries, pk=request.POST["share"])
            services.share_item(it, series, access.person_of(request.user))
            messages.success(request, f"Shared with {series}: it shows in its next meeting too.")
            return redirect("cadence:item", pk)
        if not can_update:
            raise PermissionDenied
        if form.is_valid():
            d = form.cleaned_data
            try:
                services.update_item(it, access.person_of(request.user), status=d["status"],
                                     due_date=d["due_date"], progress=d["progress"],
                                     responsible=d.get("responsible") if can_reassign else None)
                messages.success(request, f"{it.code} updated.")
                return redirect("cadence:item", pk)
            except ValidationError as exc:
                _errors(request, exc)
    history = []
    from records.models import AuditEvent

    for ev in AuditEvent.objects.filter(table__iexact="item", object_id=str(it.pk)).order_by("-at")[:30]:
        history.append(ev)
    shares = it.shares.filter(active=True).select_related("series")
    series = MeetingSeries.objects.exclude(pk=it.home_meeting.series_id).exclude(
        pk__in=[s.series_id for s in shares]) if can_reassign else []
    return render(request, "cadence/item.html", {"it": it, "form": form, "can_update": can_update,
                                                 "history": history, "shares": shares, "series": series})
