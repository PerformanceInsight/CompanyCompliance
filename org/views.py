"""Admin (the app's own set-up screens, as in the prototype): Setup Checklist, Organisation, People and Groups,
Impact Matrix, Rules, Security and Licence. Each screen sits behind its Django permission (roles per account).
Django's admin is still there as Setup (/setup/) for system administrators and reference data.
"""
from django.contrib import messages
from django.contrib.auth.forms import SetPasswordForm
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from access.models import UserGroup
from accounts.models import Account, AccountMembership
from core import modules
from core.licence import LicenceLimitReached
from core.views import account_required
from org import invite as invites
from org import matrix as matrices
from org import rules as rule_book
from org import services
from org.forms import (AddLevelForm, ExternalForm, GroupForm, InviteForm, NodeForm, PersonForm, ProfileForm,
                       RoleForm)
from org.models import ImpactMatrix, OrgNode, PeopleGroup, Person, RoleAssignment

MANAGE_PEOPLE = "access.manage_account_users"


def needs(*perms):
    """account_required plus every permission named (from the user's roles in this account)."""
    def decorate(view):
        @account_required
        def wrapper(request, *args, **kwargs):
            if not all(request.user.has_perm(p) for p in perms):
                raise PermissionDenied
            return view(request, *args, **kwargs)
        wrapper.__name__ = view.__name__
        wrapper.__doc__ = view.__doc__
        return wrapper
    return decorate


def _page(request, template, section, **context):
    return render(request, template, {"admin_section": section, **context})


# -- Setup Checklist

def checklist(account):
    """The set-up steps, each ticked from the account's data (nothing stored). The first three are enough to
    start."""
    from core.licence import enabled

    companies = OrgNode.companies()
    profiles_done = companies.exists() and all(
        hasattr(c, "profile") and c.profile.complete for c in companies.select_related("profile"))
    people = Person.counted_users().count()
    boards = PeopleGroup.objects.filter(members__isnull=False).exists()
    admins = RoleAssignment.objects.filter(role=RoleAssignment.COMPANY_ADMIN).exists()
    licensed = (not enabled()) or account.subscriptions.exclude(licence_id="").exists()
    return [
        {"title": "Companies", "what": "Add each company, with its registration number, financial year end and "
                                       "registered office.", "done": profiles_done, "url": "org_tree"},
        {"title": "Business units", "what": "Add the business units of each company (optional).",
         "done": OrgNode.objects.filter(level=OrgNode.BUSINESS_UNIT, active=True).exists(), "url": "org_tree",
         "optional": True},
        {"title": "People", "what": "Invite the people who use the app, and add external parties such as the "
                                    "auditors.", "done": people > 1, "url": "people"},
        {"title": "Groups", "what": "Put the directors in the Board group, and set up EXCO and other groups.",
         "done": boards, "url": "people"},
        {"title": "Roles at levels", "what": "Name a company admin, managers and the compliance group for each "
                                             "company.", "done": admins, "url": "people"},
        {"title": "Impact matrix", "what": "Check the 5 × 5 matrix, or choose another size and name the steps your "
                                           "own way.", "done": ImpactMatrix.objects.filter(version__gt=1).exists(),
         "url": "matrix", "optional": True},
        {"title": "Rules", "what": "Alert days, resolution thresholds, recording retention and other rules "
                                   "(South Africa pack defaults).",
         "done": rule_book_set(), "url": "rules", "optional": True},
        {"title": "Compliance requirements", "what": "Add the company's compliance requirements, from the South "
                                                    "Africa pack or your own, each with a responsible person.",
         "done": _has_requirements(), "url": "compliance_setup", "optional": True},
        {"title": "Two-factor sign-in", "what": "Decide whether everyone must use two-factor sign-in.",
         "done": account.two_factor == Account.TWO_FACTOR_REQUIRED, "url": "security", "optional": True},
        {"title": "Licence", "what": "Each module's licence (free until you add a paid one).", "done": licensed,
         "url": "subscription"},
    ]


def _has_requirements():
    from compliance.models import Requirement

    return Requirement.objects.exists()


def rule_book_set():
    from org.models import Setting

    return Setting.objects.exists()


@account_required
def admin_home(request):
    if not (request.user.has_perm("org.view_orgnode") or request.user.has_perm(MANAGE_PEOPLE)):
        raise PermissionDenied
    steps = checklist(request.account)
    counted = [s for s in steps if not s.get("optional")]
    return _page(request, "org/admin_home.html", "checklist", steps=steps,
                 done=sum(1 for s in counted if s["done"]), total=len(counted),
                 cards=_licence_summary(request.account))


def _licence_summary(account):
    from core.licence import enabled, module_rows

    return module_rows(account) if enabled() else []


# -- Organisation

@needs("org.view_orgnode")
def org_tree(request):
    show_all = request.GET.get("all") == "1"
    nodes = OrgNode.tree(include_inactive=show_all)
    from core.licence import enabled, module_rows
    return _page(request, "org/tree.html", "org", nodes=nodes, show_all=show_all,
                 add_form=AddLevelForm(), licence=module_rows(request.account) if enabled() else [])


@needs("org.add_orgnode")
@require_POST
def company_add(request):
    form = AddLevelForm(request.POST)
    if form.is_valid():
        try:
            node = services.create_company(form.cleaned_data["name"], request.user)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect("org_tree")
        messages.success(request, f"Added {node}. Fill in its details below.")
        return redirect("org_node", node.pk)
    return redirect("org_tree")


@needs("org.add_orgnode")
@require_POST
def child_add(request, pk):
    parent = get_object_or_404(OrgNode, pk=pk)
    form = AddLevelForm(request.POST)
    level = request.POST.get("level", "")
    if form.is_valid():
        try:
            node = services.create_child(parent, level, form.cleaned_data["name"])
            messages.success(request, f"Added {node} under {parent}.")
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
    return redirect("org_node", pk)


@needs("org.view_orgnode")
def org_node(request, pk):
    node = get_object_or_404(OrgNode, pk=pk)
    can_change = request.user.has_perm("org.change_orgnode")
    profile = getattr(node, "profile", None) if node.level == OrgNode.COMPANY else None
    form = NodeForm(request.POST or None, instance=node, prefix="n")
    profile_form = ProfileForm(request.POST or None, instance=profile, prefix="p") if profile else None
    if request.method == "POST":
        if not can_change:
            raise PermissionDenied
        if form.is_valid() and (profile_form is None or profile_form.is_valid()):
            try:
                with transaction.atomic():
                    node = form.save(commit=False)
                    node.full_clean()
                    node.save()
                    if profile_form:
                        profile_form.save()
            except ValidationError as exc:
                messages.error(request, " ".join(exc.messages))
            else:
                messages.success(request, f"Saved {node}.")
                return redirect("org_node", node.pk)
    return _page(request, "org/node.html", "org", node=node, form=form, profile_form=profile_form,
                 can_change=can_change, children=node.children.order_by("name"),
                 add_form=AddLevelForm(), groups=node.people_groups.all(),
                 roles=node.role_assignments.select_related("person"),
                 matrix=ImpactMatrix.for_node(node))


# -- People and groups

def _can_see_rates(user):
    return user.has_perm("org.view_rates")


@needs(MANAGE_PEOPLE)
def people(request):
    q = request.GET.get("q", "").strip()
    persons = Person.objects.select_related("user", "home")
    if q:
        from django.db.models import Q

        persons = persons.filter(Q(first_name__icontains=q) | Q(last_name__icontains=q) | Q(email__icontains=q))
    roles = {}
    for a in RoleAssignment.objects.select_related("node"):
        roles.setdefault(a.person_id, []).append(f"{a.get_role_display()}, {a.node}")
    users = [p for p in persons if p.kind == Person.USER]
    for p in users:
        p.role_list = roles.get(p.pk, [])
    return _page(request, "org/people.html", "people", users=users, q=q,
                 externals=[p for p in persons if p.kind == Person.EXTERNAL],
                 groups=PeopleGroup.objects.select_related("node").prefetch_related("members"),
                 show_rates=_can_see_rates(request.user), modules=modules.all_modules(),
                 counted=Person.counted_users().count())


@needs(MANAGE_PEOPLE)
def person_invite(request):
    account = request.account
    form = InviteForm(request.POST or None, modules=modules.all_modules(),
                      initial={"home": request.org_node.pk if request.org_node else None})
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            person, created = invites.invite(
                account, request.user, email=d["email"], first_name=d["first_name"], last_name=d["last_name"],
                groups=d["groups"], home=d["home"], job_title=d["job_title"],
                cadence_access=d["cadence_access"], compliance_access=d["compliance_access"])
        except LicenceLimitReached as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            sent = person.notifications.order_by("-pk").first()
            note = "" if sent is None or sent.status == sent.SENT else " The email could not be sent: " + sent.error
            messages.success(request, f"Invited {person}. " + (
                "We emailed a link to choose a password." if created else
                "This email already had a login: we told them they now have access here.") + note)
            return redirect("people")
    return _page(request, "org/form.html", "people", form=form, title="Invite User", back="people",
                 intro="We email a link to choose a password. Someone who already has a login (in this or another "
                       "Performance Insight app) keeps it and gets access here.")


def _own_login(person, account):
    user = person.user
    return user is not None and not user.is_superuser and not user.memberships.exclude(account=account).exists()


@needs(MANAGE_PEOPLE)
def person_edit(request, pk):
    person = get_object_or_404(Person, pk=pk)
    account = request.account
    can_edit_login = person.user_id is None or _own_login(person, account)
    form = PersonForm(request.POST or None, instance=person, modules=modules.all_modules(),
                      show_rate=_can_see_rates(request.user), can_edit_login=can_edit_login)
    role_form = RoleForm(prefix="r")
    if request.method == "POST" and form.is_valid():
        if person.user_id == request.user.pk and not form.cleaned_data.get("active", True):
            messages.error(request, "You can't take away your own access.")
            return redirect("person_edit", pk)
        try:
            with transaction.atomic():
                person = form.save()
                if person.user_id:
                    user = person.user
                    if can_edit_login:
                        user.first_name, user.last_name = person.first_name, person.last_name
                        user.email = person.email
                        user.save(update_fields=["first_name", "last_name", "email"])
                    AccountMembership.objects.filter(user=user, account=account).update(active=person.active)
                    if "groups" in form.cleaned_data:
                        chosen = set(form.cleaned_data["groups"])
                        for g in UserGroup.objects.all():
                            (g.members.add if g in chosen else g.members.remove)(user)
        except LicenceLimitReached as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            messages.success(request, f"Saved {person}.")
            return redirect("people")
    return _page(request, "org/person.html", "people", form=form, person=person, role_form=role_form,
                 roles=person.role_assignments.select_related("node"), can_edit_login=can_edit_login,
                 can_reinvite=person.user_id and not person.user.has_usable_password())


@needs(MANAGE_PEOPLE)
@require_POST
def person_reinvite(request, pk):
    person = get_object_or_404(Person, pk=pk, kind=Person.USER, user__isnull=False)
    note = invites.send_invitation(request.account, request.user, person, not person.user.has_usable_password())
    if note.status == note.SENT:
        messages.success(request, f"Sent the invitation to {person.email} again.")
    else:
        messages.error(request, f"The email could not be sent: {note.error}")
    return redirect("person_edit", pk)


@needs(MANAGE_PEOPLE)
@require_POST
def role_add(request, pk):
    person = get_object_or_404(Person, pk=pk)
    form = RoleForm(request.POST, prefix="r", instance=RoleAssignment(person=person))
    if form.is_valid():
        try:
            form.instance.full_clean()
            form.save()
            messages.success(request, f"{person} is now {form.instance.get_role_display().lower()} at "
                                      f"{form.instance.node}.")
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
    return redirect("person_edit", pk)


@needs(MANAGE_PEOPLE)
@require_POST
def role_remove(request, pk, role_pk):
    RoleAssignment.objects.filter(pk=role_pk, person_id=pk).delete()
    return redirect("person_edit", pk)


@needs(MANAGE_PEOPLE)
def external_add(request):
    form = ExternalForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        person = form.save(commit=False)
        person.kind = Person.EXTERNAL
        person.cadence_access = person.compliance_access = False
        person.save()
        messages.success(request, f"Added {person} as an external party.")
        return redirect("people")
    return _page(request, "org/form.html", "people", form=form, title="Add External Party", back="people",
                 intro="External parties (auditors, advisers) see only the meetings and documents shared with them, "
                       "view and attend only. They can't hold a role or sign.")


@needs("org.change_peoplegroup")
def group_edit(request, pk=None):
    group = get_object_or_404(PeopleGroup, pk=pk) if pk else None
    initial = {} if group else {"node": request.org_node.pk if request.org_node else None}
    form = GroupForm(request.POST or None, instance=group, initial=initial)
    if request.method == "POST" and form.is_valid():
        group = form.save()
        messages.success(request, f"Saved the group {group.name}.")
        return redirect("people")
    return _page(request, "org/form.html", "people", form=form, back="people",
                 title=f"Group: {group.name}" if group else "Add Group",
                 intro="Named sets of people, such as the Board or EXCO, used to invite them to meetings and "
                       "for resolutions.")


# -- Impact matrix

@needs("org.view_impactmatrix")
def matrix(request):
    node = request.org_node
    if node is None:
        messages.error(request, "Add a company first.")
        return redirect("org_tree")
    current = ImpactMatrix.for_node(node)
    own = current is not None and current.node_id == node.pk
    can_change = request.user.has_perm("org.add_impactmatrix")
    size = int(request.GET.get("size") or (current.size if current else matrices.DEFAULT_SIZE))
    if size not in matrices.SIZES:
        size = matrices.DEFAULT_SIZE
    if request.method == "POST":
        if not can_change:
            raise PermissionDenied
        if "remove_override" in request.POST and node.level != OrgNode.COMPANY:
            matrices.remove_override(node)
            messages.success(request, f"{node} uses its company's matrix again.")
            return redirect("matrix")
        size = int(request.POST.get("size", size))
        p_labels = [request.POST.get(f"p{i}", "") for i in range(1, size + 1)]
        i_labels = [request.POST.get(f"i{i}", "") for i in range(1, size + 1)]
        cells = {}
        for p in range(1, size + 1):
            for i in range(1, size + 1):
                try:
                    cells[f"{p},{i}"] = int(request.POST.get(f"c{p}_{i}", -1))
                except ValueError:
                    cells[f"{p},{i}"] = -1
        try:
            saved = matrices.save_version(node, size, p_labels, i_labels, cells, request.user)
        except ValueError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"Saved version {saved.version} of the matrix for {node}. Ratings already "
                                      "given keep the matrix they were made with.")
            return redirect("matrix")
    # the grid to edit: the current matrix, or the default one for a new size
    if current and current.size == size:
        p_labels, i_labels, cells = current.probability_labels, current.impact_labels, current.cells
    else:
        p_labels = matrices.labels_for(size, matrices.PROBABILITY, current.probability_labels if current else None)
        i_labels = matrices.labels_for(size, matrices.IMPACT, current.impact_labels if current else None)
        cells = matrices.default_cells(size)
    rows = [{"p": p, "label": p_labels[p - 1],
             "cells": [{"i": i, "score": p * i, "band": cells[f"{p},{i}"]} for i in range(1, size + 1)]}
            for p in range(size, 0, -1)]
    return _page(request, "org/matrix.html", "matrix", node=node, current=current, own=own, size=size,
                 sizes=matrices.SIZES, rows=rows, impact_labels=list(enumerate(i_labels, start=1)),
                 bands=list(enumerate(matrices.BANDS)), can_change=can_change,
                 history=ImpactMatrix.objects.filter(node=node).order_by("-version")[:10])


# -- Rules (settings with inheritance)

@needs("org.view_setting")
def rules(request):
    node = request.org_node
    if node is None:
        messages.error(request, "Add a company first.")
        return redirect("org_tree")
    can_change = request.user.has_perm("org.change_setting")
    if request.method == "POST":
        if not can_change:
            raise PermissionDenied
        key = request.POST.get("key", "")
        if key in rule_book.RULES:
            if "clear" in request.POST:
                rule_book.clear(key, node)
                messages.success(request, f"{rule_book.RULES[key].label}: back to the value from above.")
            else:
                try:
                    rule_book.set_value(key, node, request.POST.get("value", ""), request.user)
                    messages.success(request, f"Saved {rule_book.RULES[key].label.lower()} for {node}.")
                except ValueError as exc:
                    messages.error(request, f"{rule_book.RULES[key].label}: {exc}")
        return redirect("rules")
    groups = {}
    for key, rule in rule_book.RULES.items():
        if node.level != OrgNode.COMPANY and rule.company_only:
            continue
        value, source = rule_book.resolve(key, node)
        groups.setdefault(rule.group, []).append({
            "key": key, "rule": rule, "value": value, "shown": rule.show(value),
            "own": isinstance(source, OrgNode) and source.pk == node.pk,
            "source": source if source is not None else "Default",
            "input": ", ".join(str(v) for v in value) if rule.kind == "int_list" else value,
            "module": modules.get(rule.module).name if rule.module else ""})
    return _page(request, "org/rules.html", "rules", node=node, groups=groups, can_change=can_change)


# -- Security (two-factor policy, sign-in rules)

@needs(MANAGE_PEOPLE)
def security(request):
    from django.conf import settings

    users = Person.counted_users().select_related("user")
    with_2fa = sum(1 for p in users if p.user.has_two_factor)
    return _page(request, "org/security.html", "security", choices=Account.TWO_FACTOR_CHOICES,
                 with_2fa=with_2fa, total=len(users), lockout_attempts=settings.AXES_FAILURE_LIMIT,
                 lockout_minutes=settings.LOCKOUT_MINUTES, idle_minutes=settings.SESSION_IDLE_MINUTES,
                 session_hours=settings.SESSION_COOKIE_AGE // 3600,
                 can_see_log=request.user.has_perm("accounts.view_securityevent"))


# -- accepting an invitation (no account or sign-in needed: the link is the proof)

def invite_accept(request, token):
    user = invites.user_for(token)
    if user is None:
        return render(request, "org/invite_used.html", status=400)
    form = SetPasswordForm(user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        from core.security import password_change_reason

        password_change_reason("Chose a password from the invitation")
        form.save()
        messages.success(request, "Your password is set. Sign in to start.")
        return redirect("login")
    return render(request, "org/invite_accept.html", {"form": form, "invited": user})

