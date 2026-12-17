"""Deleting a login safely.

A login (User) lives in the shared schema, but every account keeps its own rows that point at it (User Group
members, Role users, uploaded by, responsible person, change log ...). The database only sees the rows in the
schema that is active, so a plain delete fails as soon as the login is linked in another account. These helpers
clear those links in every account first: many-to-many rows are removed and "set null" links are emptied,
so the account's records stay and only lose the name of the deleted login.
"""
from django.db import connection, models
from django_tenants.utils import get_public_schema_name, get_tenant_model, tenant_context

from .models import User


def _tenant_links():
    """(model, field) pairs in account (tenant) apps that point at User."""
    from django.conf import settings
    tenant_apps = {a.rsplit(".", 1)[-1] for a in settings.TENANT_APPS} - {a.rsplit(".", 1)[-1] for a in settings.SHARED_APPS}
    links = []
    # include_hidden: links declared with related_name="+" (the change log) are hidden but still point here.
    for rel in User._meta.get_fields(include_hidden=True):
        if not (rel.auto_created and not rel.concrete and (rel.one_to_many or rel.many_to_many)):
            continue
        model = rel.related_model
        if model._meta.app_label in tenant_apps:
            links.append((model, rel.field))
    return links


def clear_account_links(users):
    """Remove every account's links to these users, in every account schema."""
    ids = [u.pk for u in users]
    if not ids:
        return
    links = _tenant_links()
    for account in get_tenant_model().objects.exclude(schema_name=get_public_schema_name()):
        with tenant_context(account):
            for model, field in links:
                if field.many_to_many:
                    through = field.remote_field.through
                    through.objects.filter(**{f"{field.m2m_reverse_field_name()}__in": ids}).delete()
                elif field.remote_field.on_delete is models.SET_NULL:
                    model._base_manager.filter(**{f"{field.name}__in": ids}).update(**{field.name: None})
                else:
                    model._base_manager.filter(**{f"{field.name}__in": ids}).delete()


def delete_users(users):
    """Delete logins: clear their links in every account, then delete them from inside an account schema
    (the shared schema has no account tables, so Django's checks for related rows need an account)."""
    users = list(users)
    if not users:
        return
    clear_account_links(users)
    if connection.schema_name != get_public_schema_name():
        for u in users:
            u.delete()
        return
    first = get_tenant_model().objects.exclude(schema_name=get_public_schema_name()).first()
    if first is None:
        for u in users:
            u.delete()
        return
    with tenant_context(first):
        for u in users:
            u.delete()
