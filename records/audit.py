"""Audit history: every add, change and removal of business and access records, with who did it and the values
before and after. Reused from Safety Compliance Insight's change log (compliance/audit.py), storing before/after as
data. Hooked up in RecordsConfig.ready(); the user comes from core.middleware.CurrentUserMiddleware; changes made by
commands are logged without a user ("System").

Apps logged: AUDITED_APPS (add each module's app here when it gets tables). Cost rates are logged by field name
only, never their values (like SCI's restricted personal details).
"""
from django.apps import apps
from django.db import connection
from django.db.models.signals import m2m_changed, post_delete, post_save, pre_save
from django_tenants.utils import get_public_schema_name

from core.middleware import get_current_user
from core.templatetags.pi_text import proper_case

AUDITED_APPS = ("org", "records", "access", "cadence", "compliance")
NOT_LOGGED = {"AuditEvent", "Notification", "AppliedDefault"}
VALUES_HIDDEN = {("Person", "hourly_rate"), ("Party", "id_number"), ("Party", "address")}
SKIP_FIELDS = {"id", "uploaded", "created", "sent", "at", "updated", "path", "depth", "utterances",
               "last_chunk_at", "chunks"}


def _logged_models():
    for label in AUDITED_APPS:
        try:
            config = apps.get_app_config(label)
        except LookupError:
            continue
        for model in config.get_models():
            if model.__name__ not in NOT_LOGGED:
                yield model


def _in_account():
    return connection.schema_name != get_public_schema_name()


def _user():
    u = get_current_user()
    return u if u is not None and getattr(u, "is_authenticated", False) else None


def _value(obj, field):
    if field.is_relation:
        related = getattr(obj, field.name, None)
        return "" if related is None else str(related)
    value = getattr(obj, field.attname)
    if hasattr(value, "name"):  # files
        return value.name or ""
    return value if isinstance(value, (bool, int, list, dict)) or value is None else str(value)


def _fields(model):
    return [f for f in model._meta.concrete_fields if f.name not in SKIP_FIELDS]


def _describe(instance):
    from django.core.exceptions import ObjectDoesNotExist

    try:
        return str(instance)
    except ObjectDoesNotExist:
        return f"{proper_case(str(instance._meta.verbose_name))} #{instance.pk}"


def _write(instance, action, changes=None):
    from .models import AuditEvent

    user = _user()
    AuditEvent.objects.create(
        user=user, username=user.get_username() if user else "", action=action,
        table=proper_case(str(instance._meta.verbose_name)), object_id=str(instance.pk),
        object_repr=_describe(instance)[:300], changes=changes or [])


def remember_old(sender, instance, raw=False, **kwargs):
    if raw or not _in_account() or not instance.pk:
        instance._audit_old = None
        return
    instance._audit_old = sender.objects.filter(pk=instance.pk).first()


def after_save(sender, instance, created, raw=False, **kwargs):
    if raw or not _in_account():
        return
    if created:
        _write(instance, "added")
        return
    old = getattr(instance, "_audit_old", None)
    if old is None:
        return
    changes = []
    for f in _fields(sender):
        before, after = _value(old, f), _value(instance, f)
        if before != after:
            name = proper_case(str(f.verbose_name))
            if (sender.__name__, f.name) in VALUES_HIDDEN:
                changes.append({"field": name, "before": "(hidden)", "after": "(hidden)"})
            else:
                changes.append({"field": name, "before": before, "after": after})
    if changes:
        _write(instance, "changed", changes)


def after_delete(sender, instance, **kwargs):
    if _in_account():
        _write(instance, "removed")


def m2m(sender, instance, action, model, pk_set, **kwargs):
    if not _in_account() or action not in ("post_add", "post_remove", "post_clear"):
        return
    if type(instance).__name__ in NOT_LOGGED:
        return
    field = next((f for f in type(instance)._meta.many_to_many if f.remote_field.through is sender), None)
    if field is None:  # reverse side of the relation: log it on the other model's side only
        return
    name = proper_case(str(field.verbose_name))
    if action != "post_clear" and not pk_set:
        return
    if action == "post_clear":
        change = {"field": name, "before": "(all)", "after": ""}
    else:
        items = ", ".join(str(o) for o in model.objects.filter(pk__in=pk_set or []))
        change = {"field": name, "before": "" if action == "post_add" else items,
                  "after": items if action == "post_add" else ""}
    _write(instance, "changed", [change])


def connect():
    for model in _logged_models():
        uid = f"audit-{model._meta.label}"
        pre_save.connect(remember_old, sender=model, dispatch_uid=uid + "-pre")
        post_save.connect(after_save, sender=model, dispatch_uid=uid + "-post")
        post_delete.connect(after_delete, sender=model, dispatch_uid=uid + "-del")
        for f in model._meta.many_to_many:
            if not f.remote_field.through._meta.auto_created:
                continue
            m2m_changed.connect(m2m, sender=f.remote_field.through,
                                dispatch_uid=f"audit-m2m-{model._meta.label}-{f.name}")
