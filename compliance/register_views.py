"""Registers (directors, shareholders and shares, beneficial ownership, organogram), parties, the report library
and packs. The company is the one chosen in the top bar; every register takes ?at=YYYY-MM-DD ("as at").

Everyone with the module sees the registers; ID numbers and addresses need compliance.view_party_details.
Changes need the add/change permission of the record (directorentry, sharetransaction, shareclass,
ownershiplink, party, pack)."""
import json
from datetime import date

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date

from compliance import packs, registers, reports
from compliance.forms import DirectorForm, LinkForm, PackForm, PartyForm, ShareClassForm, TransactionForm
from compliance.models import DirectorEntry, OwnershipLink, Pack, Party, ShareClass, ShareTransaction
from compliance.views import _errors, _level, module_view
from org.models import OrgNode


def _company(request):
    level = _level(request)
    return level.company if level else None


def _at(request):
    return parse_date(request.GET.get("at") or "") or timezone.localdate()


def _details(user):
    return user.has_perm("compliance.view_party_details")


def _need(request, perm):
    if not request.user.has_perm(perm):
        raise PermissionDenied


def _form_errors(form, exc):
    for field, msgs in getattr(exc, "message_dict", {"__all__": exc.messages}).items():
        form.add_error(field if field in form.fields else None, msgs)


def _page(request, template, tab, company, **ctx):
    return render(request, template, {"tab": tab, "company": company,
                                      "comp_menu": "library" if tab == "library" else "registers", "at": _at(request),
                                      "today": timezone.localdate(), "can_see_details": _details(request.user),
                                      **ctx})


def _no_company(request):
    messages.error(request, "Add a company first (Admin › Organisation).")
    return redirect("compliance:landing")


@module_view
def registers_home(request):
    return redirect("compliance:directors")


# ---------------------------------------------------------------- directors

@module_view
def directors(request):
    company = _company(request)
    if company is None:
        return _no_company(request)
    form = DirectorForm(request.POST or None, company=company, initial={"appointed": timezone.localdate()})
    if request.method == "POST":
        _need(request, "compliance.add_directorentry")
        if form.is_valid():
            entry = form.save(commit=False)
            entry.company, entry.created_by = company, request.user
            try:
                registers.check_director(entry)
                entry.save()
                messages.success(request, f"Added {entry.party} to the directors register.")
                return redirect("compliance:directors")
            except ValidationError as exc:
                _form_errors(form, exc)
    at = _at(request)
    current, pending = registers.directors(company, at)
    history = request.GET.get("history") == "1"
    everyone = DirectorEntry.objects.filter(company=company).select_related("party", "resolution") if history else []
    return _page(request, "compliance/reg_directors.html", "directors", company, current=current, pending=pending,
                 history=history, everyone=everyone, form=form, show_form=request.method == "POST")


@module_view
def director_edit(request, pk):
    entry = get_object_or_404(DirectorEntry.objects.select_related("company", "party"), pk=pk)
    _need(request, "compliance.change_directorentry")
    form = DirectorForm(request.POST or None, instance=entry, company=entry.company)
    if request.method == "POST" and form.is_valid():
        entry = form.save(commit=False)
        try:
            registers.check_director(entry)
            entry.save()
            messages.success(request, f"Saved {entry.party}.")
            return redirect("compliance:directors")
        except ValidationError as exc:
            _form_errors(form, exc)
    return _page(request, "compliance/reg_form.html", "directors", entry.company, form=form,
                 heading=f"{entry.party}: {entry.get_role_display()}",
                 note="To end the appointment, fill in Ceased and the reason. The entry stays in the history.")


# ---------------------------------------------------------------- shares

@module_view
def shares(request):
    company = _company(request)
    if company is None:
        return _no_company(request)
    class_form = ShareClassForm(request.POST if request.POST.get("form") == "class" else None, prefix="c")
    tx_form = TransactionForm(request.POST if request.POST.get("form") == "tx" else None, company=company,
                              prefix="t", initial={"date": timezone.localdate()})
    if request.method == "POST":
        if request.POST.get("form") == "class":
            _need(request, "compliance.add_shareclass")
            if class_form.is_valid():
                c = class_form.save(commit=False)
                c.company = company
                if ShareClass.objects.filter(company=company, name__iexact=c.name).exists():
                    class_form.add_error("name", "There is already a class with this name.")
                else:
                    c.save()
                    messages.success(request, f"Added {c}.")
                    return redirect("compliance:shares")
        else:
            _need(request, "compliance.add_sharetransaction")
            if tx_form.is_valid():
                t = tx_form.save(commit=False)
                t.company = company
                try:
                    registers.record(t, request.user)
                    messages.success(request, f"Recorded: {t}.")
                    return redirect("compliance:shares")
                except ValidationError as exc:
                    _form_errors(tx_form, exc)
    at = _at(request)
    classes = [{"c": c, "issued": registers.issued(company, at, c)} for c in ShareClass.objects.filter(company=company)]
    tx = ShareTransaction.objects.filter(company=company, date__lte=at).select_related(
        "share_class", "from_party", "to_party", "resolution").order_by("-date", "-id")
    return _page(request, "compliance/reg_shares.html", "shares", company, classes=classes,
                 holders=registers.holders(company, at), transactions=tx, class_form=class_form, tx_form=tx_form,
                 show_tx=request.POST.get("form") == "tx", show_class=request.POST.get("form") == "class")


# ---------------------------------------------------------------- beneficial ownership and organogram

@module_view
def beneficial(request):
    company = _company(request)
    if company is None:
        return _no_company(request)
    form = LinkForm(request.POST or None, initial={"valid_from": timezone.localdate()})
    if request.method == "POST":
        if request.POST.get("end"):
            _need(request, "compliance.change_ownershiplink")
            link = get_object_or_404(OwnershipLink, pk=request.POST["end"])
            link.valid_to = parse_date(request.POST.get("valid_to") or "") or timezone.localdate()
            try:
                registers.check_link(link)
                link.save(update_fields=["valid_to"])
                messages.success(request, f"Ended: {link}.")
            except ValidationError as exc:
                _errors(request, exc)
            return redirect("compliance:beneficial")
        _need(request, "compliance.add_ownershiplink")
        if form.is_valid():
            link = form.save(commit=False)
            try:
                registers.check_link(link)
                link.save()
                messages.success(request, f"Added: {link}.")
                return redirect("compliance:beneficial")
            except ValidationError as exc:
                _form_errors(form, exc)
    at = _at(request)
    links = OwnershipLink.objects.select_related("owner", "owned").order_by("owned__name", "-percent")
    return _page(request, "compliance/reg_beneficial.html", "beneficial", company,
                 owners=registers.beneficial_owners(company, at), everyone=registers.effective_owners(company, at),
                 threshold=registers.threshold(company), links=links, form=form,
                 show_form=request.method == "POST")


@module_view
def organogram(request):
    company = _company(request)
    if company is None:
        return _no_company(request)
    at = _at(request)
    return _page(request, "compliance/reg_organogram.html", "organogram", company,
                 root=registers.tree(registers.party_for_company(company), at), threshold=registers.threshold(company))


# ---------------------------------------------------------------- parties

@module_view
def parties(request):
    company = _company(request)
    if company is not None:
        registers.party_for_company(company)
    return _page(request, "compliance/reg_parties.html", "parties", company,
                 parties=Party.objects.select_related("person", "company"))


@module_view
def party_edit(request, pk=None):
    party = get_object_or_404(Party, pk=pk) if pk else Party()
    _need(request, "compliance.change_party" if pk else "compliance.add_party")
    form = PartyForm(request.POST or None, instance=party, can_see_details=_details(request.user))
    if request.method == "POST" and form.is_valid():
        party = form.save(commit=False)
        try:
            registers.check_party(party)
            party.save()
            messages.success(request, f"Saved {party}.")
            nxt = request.GET.get("next", "")
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else "compliance:parties")
        except ValidationError as exc:
            _form_errors(form, exc)
    return _page(request, "compliance/reg_form.html", "parties", _company(request), form=form,
                 heading=str(party) if pk else "New Party",
                 note="One record per person or entity, used in every register and company of this account."
                 + ("" if _details(request.user) else " ID numbers and addresses are hidden from you."))


# ---------------------------------------------------------------- reports and packs

@module_view
def report_pdf(request, key):
    if key not in reports.REPORTS:
        raise PermissionDenied
    company = _company(request)
    if company is None:
        return _no_company(request)
    at = _at(request)
    data = reports.pdf(key, company, at, can_see_details=_details(request.user))
    response = HttpResponse(data, content_type="application/pdf")
    name = f"{reports.title(key)} - {company.name} - {at:%Y-%m-%d}.pdf".replace('"', "")
    response["Content-Disposition"] = f'inline; filename="{name}"'
    return response


@module_view
def library(request):
    company = _company(request)
    if company is None:
        return _no_company(request)
    today = timezone.localdate()
    again = Pack.objects.filter(pk=request.GET.get("again"), company=company).first()
    initial = {"kind": Pack.COMPLIANCE, "as_at": today, "period_from": date(today.year - 1, today.month, 1),
               "sections": packs.DEFAULTS[Pack.COMPLIANCE],
               "title": f"Compliance pack {today.year} - {company.name}"}
    if again is not None:
        initial.update({"kind": again.kind, "sections": again.sections, "separate": again.separate,
                        "title": again.title, "period_from": again.period_from})
    form = PackForm(request.POST or None, initial=initial)
    if request.method == "POST":
        _need(request, "compliance.add_pack")
        if form.is_valid():
            d = form.cleaned_data
            try:
                pack = packs.make(company, kind=d["kind"], title=d["title"], as_at=d["as_at"],
                                  period_from=d["period_from"], sections=d["sections"], separate_files=d["separate"],
                                  user=request.user, can_see_details=_details(request.user))
                messages.success(request, f"Made {pack}." + (" " + " ".join(pack.notes) if pack.notes else ""))
                return redirect(reverse("compliance:library") + "#packs")
            except ValueError as exc:
                messages.error(request, str(exc))
    return _page(request, "compliance/library.html", "library", company, reports=[
        (k, t, d) for k, (t, _, d) in reports.REPORTS.items()], form=form,
        packs=Pack.objects.filter(company=company).select_related("document", "created_by")[:30],
        missing=packs.missing(company, packs.DEFAULTS[Pack.COMPLIANCE]),
        filing=json.dumps(packs.DEFAULTS[Pack.FILING]),
        companies=OrgNode.companies())
