"""Setup → Users: the Photo section (add, change and remove a login's photo), as in PI-Cashflow Management."""
import shutil
import tempfile

from django.db import connection
from django.test import override_settings
from django_tenants.test.cases import TenantTestCase
from django_tenants.utils import schema_context

from accounts.models import User
from accounts.testing import subscribe
from core.test_profile import picture

MEDIA = tempfile.mkdtemp(prefix="sct-test-setup-photos-")


@override_settings(MEDIA_ROOT=MEDIA)
class SetupUserPhotoTests(TenantTestCase):
    @classmethod
    def setup_tenant(cls, tenant):
        tenant.name = "Photo Account"

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        super().setUp()
        subscribe(self.tenant)
        with schema_context("public"):
            self.admin = User.objects.create_superuser("sysadmin", "s@example.com", "Test-pass-123")
            self.pat = User.objects.create_user("pat", "pat@example.com", "Test-pass-123", first_name="Pat",
                                                last_name="Lee")
        connection.set_schema_to_public()
        self.c = self.client_class()
        self.c.force_login(self.admin)
        self.c.post("/account/set/", {"schema": self.tenant.schema_name})

    def _change(self, **extra):
        data = {"username": "pat", "first_name": "Pat", "last_name": "Lee", "email": "pat@example.com",
                "is_active": "on", "last_login_0": "", "last_login_1": "", "date_joined_0": "2026-11-21",
                "date_joined_1": "10:00:00", "memberships-TOTAL_FORMS": "0", "memberships-INITIAL_FORMS": "0",
                "_save": "Save", **extra}
        return self.c.post(f"/setup/accounts/user/{self.pat.pk}/change/", data)

    def test_change_page_has_photo_section(self):
        r = self.c.get(f"/setup/accounts/user/{self.pat.pk}/change/")
        self.assertContains(r, "Current photo")
        self.assertContains(r, 'name="photo_upload"')
        self.assertContains(r, 'name="remove_photo"')
        self.assertContains(r, 'enctype="multipart/form-data"')
        self.assertContains(r, ">PL</span>")                     # initials until there is a photo

    def test_set_and_remove_photo(self):
        r = self._change(photo_upload=picture())
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["adminform"].form.errors)
        self.pat.refresh_from_db()
        self.assertTrue(self.pat.photo)
        from PIL import Image
        with self.pat.photo.open("rb") as f:
            self.assertEqual(Image.open(f).size, (256, 256))        # cropped to a square
        listing = self.c.get("/setup/accounts/user/").content.decode()
        self.assertIn(f"/profile/photo/{self.pat.pk}/", listing, listing[listing.find("result_list"):][:1500])
        old = self.pat.photo.name
        self.assertEqual(self._change(remove_photo="on").status_code, 302)
        self.pat.refresh_from_db()
        self.assertFalse(self.pat.photo)
        self.assertFalse(self.pat.photo.storage.exists(old))       # old file removed

    def test_bad_file_is_refused(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        r = self._change(photo_upload=SimpleUploadedFile("x.png", b"not a picture", content_type="image/png"))
        self.assertEqual(r.status_code, 200)
        self.pat.refresh_from_db()
        self.assertFalse(self.pat.photo)

    def test_add_login_with_photo(self):
        r = self.c.post("/setup/accounts/user/add/", {
            "username": "newbie", "usable_password": "true", "password1": "Long-pass-12345",
            "password2": "Long-pass-12345", "photo_upload": picture(fmt="JPEG"),
            "memberships-TOTAL_FORMS": "0", "memberships-INITIAL_FORMS": "0", "_save": "Save"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(User.objects.get(username="newbie").photo)
