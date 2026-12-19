"""Shared records both modules use (tables in each account's own schema).

- Document: a file attached to any record (and a section of it), kept in the account's own folder
  (media/<schema>/documents/...), never served by URL: only through records.views.download, which checks access.
  Files are never deleted: a new version is a new row pointing at the one it replaces.
- Notification: every email (later in-app alerts) sent to someone, with the deep link to the exact item.
- AuditEvent: append-only history of every change (who, when, record, before and after values).
"""
import hashlib

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models


def document_upload_to(instance, filename):
    import uuid

    safe = "".join(c if c.isalnum() or c in "._- " else "_" for c in filename)[-120:]
    return f"documents/{instance.uploaded.strftime('%Y/%m') if instance.uploaded else 'new'}/" \
           f"{uuid.uuid4().hex[:12]}-{safe}"


class Document(models.Model):
    title = models.CharField(max_length=200)
    file = models.FileField(upload_to=document_upload_to, max_length=300)
    original_name = models.CharField(max_length=255, editable=False)
    content_type = models.CharField(max_length=120, blank=True, editable=False)
    size = models.PositiveBigIntegerField(default=0, editable=False)
    sha256 = models.CharField("file hash", max_length=64, editable=False,
                              help_text="SHA-256 of the file when it was stored: a later change to the file shows.")
    version = models.PositiveIntegerField(default=1, editable=False)
    replaces = models.OneToOneField("self", null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="replaced_by", editable=False)
    current = models.BooleanField(default=True, editable=False)
    node = models.ForeignKey("org.OrgNode", null=True, blank=True, on_delete=models.PROTECT,
                             related_name="documents", verbose_name="level")
    # what the document is attached to (any record), and where in it
    attached_type = models.ForeignKey(ContentType, null=True, blank=True, on_delete=models.PROTECT,
                                      related_name="+")
    attached_id = models.CharField(max_length=40, blank=True)
    attached_to = GenericForeignKey("attached_type", "attached_id")
    section = models.CharField(max_length=100, blank=True, help_text="E.g. an agenda item or minutes section.")
    doc_type = models.CharField("document type", max_length=40, blank=True,
                                help_text="A key from the module that attached it (e.g. id_copy); never renamed.")
    restricted = models.BooleanField(
        default=False, help_text="Personal information (ID copies, proof of address, bank details): only people who "
                                 "may see party details (compliance.view_party_details) can open it.")
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="+")
    uploaded = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "document"
        verbose_name_plural = "documents"
        ordering = ["-uploaded", "-id"]
        indexes = [models.Index(fields=["attached_type", "attached_id"])]

    def __str__(self):
        return self.title if self.version == 1 else f"{self.title} (version {self.version})"

    @staticmethod
    def hash_of(django_file):
        digest = hashlib.sha256()
        for chunk in django_file.chunks():
            digest.update(chunk)
        django_file.seek(0)
        return digest.hexdigest()

    def intact(self):
        """Is the stored file still the one that was uploaded?"""
        with self.file.open("rb") as fh:
            digest = hashlib.sha256()
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
        return digest.hexdigest() == self.sha256


class Notification(models.Model):
    QUEUED, SENT, FAILED = "queued", "sent", "failed"
    STATUSES = [(QUEUED, "Queued"), (SENT, "Sent"), (FAILED, "Failed")]

    person = models.ForeignKey("org.Person", null=True, blank=True, on_delete=models.SET_NULL,
                               related_name="notifications")
    email = models.EmailField()
    kind = models.CharField(max_length=60, help_text="What it is about, e.g. invitation, agenda_sent.")
    subject = models.CharField(max_length=250)
    link = models.CharField(max_length=500, blank=True, help_text="The page it opens (within the account).")
    channel = models.CharField(max_length=20, default="email")
    status = models.CharField(max_length=10, choices=STATUSES, default=QUEUED)
    error = models.CharField(max_length=300, blank=True)
    created = models.DateTimeField(auto_now_add=True)
    sent = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "notification"
        verbose_name_plural = "notifications"
        ordering = ["-created", "-id"]

    def __str__(self):
        return f"{self.subject} to {self.email}"


class AuditEvent(models.Model):
    """Append-only: a saved event is never changed or deleted (save and delete refuse)."""

    ADDED, CHANGED, REMOVED = "added", "changed", "removed"
    ACTIONS = [(ADDED, "Added"), (CHANGED, "Changed"), (REMOVED, "Removed")]

    at = models.DateTimeField(auto_now_add=True, db_index=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                             related_name="+")
    username = models.CharField(max_length=150, blank=True, help_text="As it was at the time; empty = System.")
    action = models.CharField(max_length=10, choices=ACTIONS)
    table = models.CharField(max_length=100)
    object_id = models.CharField(max_length=50)
    object_repr = models.CharField("record", max_length=300)
    changes = models.JSONField(default=list, blank=True,
                               help_text='[{"field", "before", "after"}] for a change; empty for added or removed.')

    class Meta:
        verbose_name = "audit event"
        verbose_name_plural = "audit history"
        ordering = ["-at", "-id"]

    def __str__(self):
        return f"{self.at:%Y-%m-%d %H:%M} {self.username or 'System'} {self.action} {self.table}: {self.object_repr}"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError("The audit history is append-only.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("The audit history is append-only.")
