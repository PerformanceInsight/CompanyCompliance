"""What was recorded and transcribed for the latest meetings, per account (for support):
    .venv/bin/python manage.py recording_check [--last 5]"""
from django.conf import settings
from django.core.management.base import BaseCommand
from django_tenants.utils import tenant_context

from accounts.models import Account
from cadence.models import Meeting


class Command(BaseCommand):
    help = "Show recordings and transcripts of the latest meetings in every account."

    def add_arguments(self, parser):
        parser.add_argument("--last", type=int, default=5)

    def handle(self, *args, last=5, **options):
        self.stdout.write(f"Transcription key set: {'yes' if settings.ASSEMBLYAI_API_KEY else 'NO'}; "
                          f"site address: {settings.SITE_URL}")
        for account in Account.objects.exclude(schema_name="public"):
            with tenant_context(account):
                self.stdout.write(f"\n{account.name}")
                for m in Meeting.objects.order_by("-start")[:last]:
                    parts = list(m.recordings.order_by("part"))
                    self.stdout.write(f"  #{m.pk} {m.title} · {m.get_status_display()} · recording "
                                      f"{'on' if m.recording_on else 'OFF'} · {len(parts)} part(s)")
                    for r in parts:
                        self.stdout.write(f"     part {r.part}: {r.get_status_display()}, {r.chunks} chunk(s), "
                                          f"{r.seconds or 0} s, transcript: {r.get_t_status_display()}"
                                          f"{' (' + r.t_error + ')' if r.t_error else ''}")
