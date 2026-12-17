"""Admin › Compliance: the company's compliance types and its country pack's requirement templates (each opens New
Requirement filled in). The alert days are rules (Admin › Rules: alert_days_before, alert_after_due)."""
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render

from compliance import pack
from compliance.forms import TypeForm
from compliance.models import ComplianceType, Requirement
from org import rules
from org.models import OrgNode
from org.views import needs


def _company(request):
    node = request.org_node
    return node.company if node is not None else OrgNode.companies().first()


@needs("compliance.view_compliancetype")
def setup(request):
    company = _company(request)
    can_change = request.user.has_perm("compliance.add_compliancetype")
    form = TypeForm(request.POST or None, prefix="new")
    if request.method == "POST":
        if not can_change or company is None:
            raise PermissionDenied
        if form.is_valid():
            try:
                with transaction.atomic():
                    ComplianceType.objects.create(company=company, name=form.cleaned_data["name"].strip(),
                                                  active=True)
                messages.success(request, f"Added {form.cleaned_data['name']}.")
            except IntegrityError:
                messages.error(request, "There is already a type with this name.")
            return redirect("compliance_setup")
    types = ComplianceType.objects.filter(company=company) if company else ComplianceType.objects.none()
    profile = getattr(company, "profile", None) if company else None
    used = set(Requirement.objects.filter(node__path__startswith=company.path).exclude(template="")
               .values_list("template", flat=True)) if company else set()
    tmpl = [{"t": t, "added": t.key in used} for t in pack.templates(profile.country if profile else "ZA")]
    days = rules.value("alert_days_before", company) if company else []
    after = rules.RULES["alert_after_due"].show(rules.value("alert_after_due", company)) if company else ""
    return render(request, "compliance/admin_setup.html", {
        "admin_section": "compliance", "company": company, "types": types, "form": form, "templates": tmpl,
        "can_change": can_change, "alert_days": days, "after_due": after,
        "can_add_requirement": request.user.has_perm("compliance.add_requirement")})


@needs("compliance.change_compliancetype")
def type_edit(request, pk):
    t = get_object_or_404(ComplianceType, pk=pk)
    form = TypeForm(request.POST or None, instance=t)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                form.save()
            messages.success(request, f"Saved {t.name}.")
            return redirect("compliance_setup")
        except IntegrityError:
            form.add_error("name", "There is already a type with this name.")
    return render(request, "compliance/admin_type.html", {"admin_section": "compliance", "form": form, "t": t})
