"""Helpers for tests."""
from datetime import date

from django_tenants.utils import schema_context


def subscribe(account, module="cadence", **fields):
    """Give a test account a subscription for a module."""
    from .models import Subscription

    with schema_context("public"):
        return Subscription.objects.get_or_create(account=account, module=module, defaults={
            "plan": "Test", "start_date": date(2000, 1, 1), **fields})[0]
