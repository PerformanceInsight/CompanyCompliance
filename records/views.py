"""Documents are handed out only here, after checking the account (the request runs in its schema) and the
permission. Every download of a file whose stored hash no longer matches is refused and logged."""
import logging

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import FileResponse
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from core.views import account_required
from org.models import OrgNode
from records import documents
from records.models import Document

log = logging.getLogger(__name__)


class UploadForm(forms.Form):
    title = forms.CharField(max_length=200, required=False)
    file = forms.FileField()


@account_required
def download(request, pk):
    if not request.user.has_perm("records.view_document"):
        raise PermissionDenied
    doc = get_object_or_404(Document, pk=pk)
    if not documents.may_open(request.user, doc):
        raise PermissionDenied
    if not doc.intact():
        log.error("Document %s (%s) no longer matches its stored hash", doc.pk, doc.file.name)
        messages.error(request, "This file was changed after it was stored, so it is not handed out. Please tell "
                                "your administrator.")
        return redirect(request.META.get("HTTP_REFERER") or "/")
    return FileResponse(doc.file.open("rb"), as_attachment="inline" not in request.GET,
                        filename=doc.original_name, content_type=doc.content_type or None)


@account_required
@require_POST
def upload_to_level(request, pk):
    """Company or business unit documents (e.g. the MOI, share certificates)."""
    if not request.user.has_perm("records.add_document"):
        raise PermissionDenied
    node = get_object_or_404(OrgNode, pk=pk)
    form = UploadForm(request.POST, request.FILES)
    if form.is_valid():
        replaces = None
        if request.POST.get("replaces"):
            replaces = get_object_or_404(Document, pk=request.POST["replaces"], node=node)
        try:
            doc = documents.store(form.cleaned_data["file"], title=form.cleaned_data["title"], user=request.user,
                                  node=node, replaces=replaces)
            messages.success(request, f"Stored {doc}.")
        except ValueError as exc:
            messages.error(request, str(exc))
    else:
        messages.error(request, "Choose a file.")
    return redirect("org_node", pk)
