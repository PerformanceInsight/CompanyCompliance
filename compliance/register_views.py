"""Registers (directors, shareholders and shares, beneficial ownership, organogram, mandates, suretyships), parties,
the report library and packs. The company is the one chosen in the top bar; every register takes ?at=YYYY-MM-DD ("as at").

Everyone with the module sees the registers; ID numbers and addresses need compliance.view_party_details.
Changes need the add/change permission of the record (directorentry, sharetransaction, shareclass,
ownershiplink, party, pack, mandate, suretyship). Files on parties, mandates and suretyships: register_files."""
import json
from datetime import date

from django.contrib import messages
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date

from compliance import attachments, packs, registers, reports
from compliance.forms import (DirectorForm, HolderForm, LinkForm, MandateForm, PackForm, PartyForm, ShareClassForm,
                              SuretyshipForm, TransactionForm)
from compliance.models import (DirectorEntry, Mandate, MandateHolder, OwnershipLink, Pack, Party, ShareClass,
                               ShareTransaction, Suretyship)
from compliance.views import _errors, _level, module_view
from org.models import OrgNode
from records import documents
from records.models import Document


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
    attachments.mark([e.party for e in [*current, *pending]])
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
    holders = registers.holders(company, at)
    attachments.mark([r["party"] for r in holders])
    return _page(request, "compliance/reg_shares.html", "shares", company, classes=classes,
                 holders=holders, transactions=tx, class_form=class_form, tx_form=tx_form,
                 show_tx=request.POST.get("form") == "tx", show_class=request.POST.get("form") == "class")


# ---------------------------------------------------------------- mandates

@module_view
def mandates(request):
    company = _company(request)
    if company is None:
        return _no_company(request)
    details = _details(request.user)
    form = MandateForm(request.POST or None, company=company, can_see_details=details,
                       initial={"granted": timezone.localdate()})
    if request.method == "POST":
        _need(request, "compliance.add_mandate")
        if form.is_valid():
            m = form.save(commit=False)
            m.company, m.created_by = company, request.user
            try:
                registers.check_mandate(m)
                m.save()
                messages.success(request, f"Added {m.name}. Now add who may sign.")
                return redirect("compliance:mandate", m.pk)
            except ValidationError as exc:
                _form_errors(form, exc)
    at = _at(request)
    in_force, pending = registers.mandates(company, at)
    attachments.mark([*in_force, *pending])
    history = request.GET.get("history") == "1"
    ended = (Mandate.objects.filter(company=company, revoked__isnull=False, revoked__lte=at) if history else [])
    return _page(request, "compliance/reg_mandates.html", "mandates", company, in_force=in_force, pending=pending,
                 history=history, ended=ended, form=form, show_form=request.method == "POST")


@module_view
def mandate(request, pk):
    m = get_object_or_404(Mandate.objects.select_related("company", "resolution"), pk=pk)
    form = HolderForm(request.POST if request.POST.get("form") == "holder" else None, company=m.company,
                      initial={"added": max(timezone.localdate(), m.granted)})
    if request.method == "POST":
        if request.POST.get("form") == "end":
            _need(request, "compliance.change_mandate")
            day = parse_date(request.POST.get("revoked") or "") or timezone.localdate()
            try:
                registers.end_mandate(m, day, request.POST.get("reason", ""))
                messages.success(request, f"{m.name} ended on {day:%-d %b %Y}. It stays in the history.")
            except ValidationError as exc:
                _errors(request, exc)
            return redirect("compliance:mandate", pk)
        _need(request, "compliance.add_mandateholder")
        if form.is_valid():
            h = form.save(commit=False)
            h.mandate, h.created_by = m, request.user
            try:
                registers.check_holder(h)
                h.save()
                messages.success(request, f"Added {h.party} to {m.name}.")
                return redirect("compliance:mandate", pk)
            except ValidationError as exc:
                _form_errors(form, exc)
    at = _at(request)
    holders = list(m.holders.select_related("party", "resolution"))
    for h in holders:
        h.on = h.added <= at and (h.removed is None or h.removed > at) and not h.pending
    attachments.mark([h.party for h in holders])
    return _page(request, "compliance/reg_mandate.html", "mandates", m.company, m=m, holders=holders, form=form,
                 show_form=request.method == "POST", **files_context(request, "mandate", m))


@module_view
def mandate_edit(request, pk):
    m = get_object_or_404(Mandate.objects.select_related("company"), pk=pk)
    _need(request, "compliance.change_mandate")
    form = MandateForm(request.POST or None, instance=m, company=m.company, can_see_details=_details(request.user))
    if request.method == "POST" and form.is_valid():
        m = form.save(commit=False)
        try:
            registers.check_mandate(m)
            m.save()
            messages.success(request, f"Saved {m.name}.")
            return redirect("compliance:mandate", pk)
        except ValidationError as exc:
            _form_errors(form, exc)
    return _page(request, "compliance/reg_form.html", "mandates", m.company, form=form, heading=m.name,
                 note="To end the mandate, use End Mandate on its page. Holders are changed there too.")


@module_view
def holder_edit(request, pk):
    h = get_object_or_404(MandateHolder.objects.select_related("mandate__company", "party"), pk=pk)
    _need(request, "compliance.change_mandateholder")
    form = HolderForm(request.POST or None, instance=h, company=h.mandate.company)
    if request.method == "POST" and form.is_valid():
        h = form.save(commit=False)
        try:
            registers.check_holder(h)
            h.save()
            messages.success(request, f"Saved {h.party}.")
            return redirect("compliance:mandate", h.mandate_id)
        except ValidationError as exc:
            _form_errors(form, exc)
    return _page(request, "compliance/reg_form.html", "mandates", h.mandate.company, form=form,
                 heading=f"{h.party}: {h.mandate.name}",
                 note="To take someone off the mandate, fill in Until. The entry stays in the history.")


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
    owners = registers.beneficial_owners(company, at)
    attachments.mark([p for p, _, _ in owners])
    attachments.mark([link.owned for link in links])
    return _page(request, "compliance/reg_beneficial.html", "beneficial", company,
                 owners=owners, everyone=registers.effective_owners(company, at),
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
                 parties=attachments.mark(Party.objects.select_related("person", "company")))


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
    extra = files_context(request, "party", party) if pk else {}
    return _page(request, "compliance/reg_form.html", "parties", _company(request), form=form, **extra,
                 heading=str(party) if pk else "New Party",
                 note="One record per person or entity, used in every register and company of this account."
                 + ("" if _details(request.user) else " ID numbers and addresses are hidden from you."))


# ---------------------------------------------------------------- suretyships

@module_view
def sureties(request):
    company = _company(request)
    if company is None:
        return _no_company(request)
    details = _details(request.user)
    form = SuretyshipForm(request.POST or None, can_see_details=details, initial={"signed": timezone.localdate()})
    if request.method == "POST":
        _need(request, "compliance.add_suretyship")
        if form.is_valid():
            s = form.save(commit=False)
            s.company, s.created_by = company, request.user
            try:
                registers.check_suretyship(s)
                s.save()
                messages.success(request, f"Added the suretyship by {s.surety}. Now add the signed copy.")
                return redirect("compliance:surety", s.pk)
            except ValidationError as exc:
                _form_errors(form, exc)
    at = _at(request)
    in_force = attachments.mark(registers.suretyships(company, at))
    history = request.GET.get("history") == "1"
    ended = attachments.mark(Suretyship.objects.filter(company=company, ended__isnull=False, ended__lte=at)
                             .select_related("surety")) if history else []
    limited = [s.limit for s in in_force if s.limit is not None]
    return _page(request, "compliance/reg_sureties.html", "sureties", company, in_force=in_force, history=history,
                 ended=ended, form=form, show_form=request.method == "POST", total=sum(limited, 0),
                 unlimited=len(in_force) - len(limited))


@module_view
def surety(request, pk):
    s = get_object_or_404(Suretyship.objects.select_related("company", "surety"), pk=pk)
    if request.method == "POST":
        _need(request, "compliance.change_suretyship")
        day = parse_date(request.POST.get("ended") or "") or timezone.localdate()
        try:
            registers.end_suretyship(s, day, request.POST.get("end_kind", ""), request.POST.get("reason", ""))
            messages.success(request, f"Ended on {day:%-d %b %Y}. It stays in the history; add the release letter "
                                      "or other proof under Files.")
        except ValidationError as exc:
            _errors(request, exc)
        return redirect("compliance:surety", pk)
    return _page(request, "compliance/reg_surety.html", "sureties", s.company, s=s, ends=Suretyship.ENDS,
                 **files_context(request, "surety", s))


@module_view
def surety_edit(request, pk):
    s = get_object_or_404(Suretyship.objects.select_related("company"), pk=pk)
    _need(request, "compliance.change_suretyship")
    form = SuretyshipForm(request.POST or None, instance=s, can_see_details=_details(request.user))
    if request.method == "POST" and form.is_valid():
        s = form.save(commit=False)
        try:
            registers.check_suretyship(s)
            s.save()
            messages.success(request, "Saved.")
            return redirect("compliance:surety", pk)
        except ValidationError as exc:
            _form_errors(form, exc)
    return _page(request, "compliance/reg_form.html", "sureties", s.company, form=form, heading=str(s),
                 note="To end it (released, cancelled or expired), use End Suretyship on its page.")


# ---------------------------------------------------------------- attachments (parties, mandates, suretyships)

def _safe_next(request, fallback):
    nxt = request.POST.get("next") or request.GET.get("next") or ""
    return nxt if nxt.startswith("/") and not nxt.startswith("//") else fallback


def files_context(request, kind, obj):
    """For compliance/_files.html: the record's current files, its document types and the upload form."""
    return {"att_kind": kind, "att_obj": obj, "att_files": attachments.files(obj, request.user),
            "att_types": attachments.TYPES[kind], "att_can_add": attachments.may_add(request.user, kind),
            "att_next": request.get_full_path()}


@module_view
def register_files(request, kind, pk):
    """GET: the record's files page. POST: add a file (or a new version of one) and go back to `next`."""
    try:
        obj = attachments.get(kind, pk)
    except (LookupError, ObjectDoesNotExist):
        raise Http404
    if request.method == "POST":
        if not attachments.may_add(request.user, kind):
            raise PermissionDenied
        upload = request.FILES.get("file")
        replaces = None
        if request.POST.get("replaces"):
            replaces = get_object_or_404(Document, pk=request.POST["replaces"], section=attachments.SECTION)
            if not documents.may_open(request.user, replaces):
                raise PermissionDenied
        if upload is None:
            messages.error(request, "Choose a file.")
        else:
            try:
                doc = attachments.add(kind, obj, upload, doc_type=request.POST.get("doc_type", ""),
                                      title=request.POST.get("title", "").strip()[:200],
                                      restricted=request.POST.get("restricted") == "1", user=request.user,
                                      replaces=replaces)
                messages.success(request, f"Stored {doc}." + (" Only people who may see party details can open "
                                                               "it." if doc.restricted else ""))
            except ValueError as exc:
                messages.error(request, str(exc))
        return redirect(_safe_next(request, request.path))
    if kind == "mandate":
        return redirect("compliance:mandate", obj.pk)
    if kind == "surety":
        return redirect("compliance:surety", obj.pk)
    company = _company(request)
    roles = {
        "directors": DirectorEntry.objects.filter(party=obj).select_related("company"),
        "mandates": MandateHolder.objects.filter(party=obj).select_related("mandate__company"),
    }
    return _page(request, "compliance/reg_party.html", "parties", company, party=obj, roles=roles,
                 history=attachments.files(obj, request.user, current_only=False),
                 **files_context(request, kind, obj))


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
