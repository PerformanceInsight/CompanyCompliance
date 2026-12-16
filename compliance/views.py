"""This module's screens are built in a later phase; for now its landing page shows what is coming."""
from django.core.exceptions import PermissionDenied
from django.shortcuts import render

from core import modules
from core.views import account_required

MODULE = __package__


@account_required
def landing(request):
    if MODULE not in {m.key for m in modules.for_user(request)}:
        raise PermissionDenied
    return render(request, f"{MODULE}/landing.html", {"module": modules.get(MODULE)})
