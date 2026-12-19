"""Storing documents: hash, version, attachment. Files are never deleted; a new version replaces the current one."""
import mimetypes

from django.contrib.contenttypes.models import ContentType
from django.db import transaction

from records.models import Document

MAX_BYTES = 50 * 1024 * 1024


def check(upload):
    if upload.size > MAX_BYTES:
        raise ValueError("Files can be up to 50 MB.")


@transaction.atomic
def store(upload, *, title, user=None, node=None, attached_to=None, section="", replaces=None, restricted=False,
          doc_type=""):
    check(upload)
    doc = Document(
        title=title or upload.name, original_name=upload.name[:255], size=upload.size,
        content_type=(getattr(upload, "content_type", "") or mimetypes.guess_type(upload.name)[0] or "")[:120],
        sha256=Document.hash_of(upload), uploaded_by=user, node=node, section=section,
        restricted=restricted, doc_type=doc_type)
    if attached_to is not None:
        doc.attached_type = ContentType.objects.get_for_model(attached_to)
        doc.attached_id = str(attached_to.pk)
    if replaces is not None:
        replaces = Document.objects.select_for_update().get(pk=replaces.pk)
        if not replaces.current:
            raise ValueError("A newer version of this document already exists.")
        doc.version, doc.replaces = replaces.version + 1, replaces
        doc.node, doc.attached_type, doc.attached_id = replaces.node, replaces.attached_type, replaces.attached_id
        doc.section = replaces.section
        Document.objects.filter(pk=replaces.pk).update(current=False)
    doc.file.save(upload.name, upload, save=False)
    doc.save()
    return doc


def may_open(user, doc):
    """Restricted documents follow the registers' rule for ID numbers and addresses (Administrators by default)."""
    return user.has_perm("records.view_document") and (
        not doc.restricted or user.has_perm("compliance.view_party_details"))


def for_record(obj, current_only=True):
    qs = Document.objects.filter(attached_type=ContentType.objects.get_for_model(obj), attached_id=str(obj.pk))
    return qs.filter(current=True) if current_only else qs
