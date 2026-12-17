"""My Profile: name, surname, email and photo, and the photo in a circle in the menu."""
import shutil
import tempfile
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image

from accounts.models import User

MEDIA = tempfile.mkdtemp(prefix="sct-test-photos-")


def picture(w=600, h=400, fmt="PNG"):
    out = BytesIO()
    Image.new("RGB", (w, h), (200, 30, 30)).save(out, fmt)
    return SimpleUploadedFile(f"me.{fmt.lower()}", out.getvalue(), content_type=f"image/{fmt.lower()}")


@override_settings(MEDIA_ROOT=MEDIA)
class ProfileTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        self.user = User.objects.create_user("johann", "j@example.com", "Test-pass-123")
        User.objects.create_user("other", "taken@example.com", "Test-pass-123")
        self.client.force_login(self.user)

    def test_appearance_choice(self):
        page = self.client.get("/profile/")
        self.assertContains(page, "<title>My Profile ·")                 # the tab title is only the title
        self.assertContains(page, "Appearance")
        for value in ("auto", "light", "dark"):
            self.assertContains(page, f'name="theme" value="{value}"')
        # every page applies the saved choice before it draws, with dark colours for "dark" and for "auto"
        home = self.client.get("/profile/").content.decode()
        self.assertIn('localStorage.getItem("theme")', home)
        self.assertIn('html[data-theme="dark"]{', home)
        self.assertIn('@media (prefers-color-scheme:dark){html:not([data-theme="light"]){', home)

    def test_update_details_and_photo(self):
        self.assertContains(self.client.get("/profile/"), "My Profile")
        r = self.client.post("/profile/", {"first_name": "Johann", "last_name": "Kruger",
                                           "email": "johann@example.com", "photo": picture()})
        self.assertRedirects(r, "/profile/", fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertEqual((self.user.display_name, self.user.initials), ("Johann Kruger", "JK"))
        self.assertTrue(self.user.photo)
        with Image.open(self.user.photo.path) as img:
            self.assertEqual(img.size, (256, 256))            # cropped to a square
        first = self.user.photo.path
        resp = self.client.get(self.user.photo_url)
        self.assertEqual((resp.status_code, resp["Content-Type"]), (200, "image/jpeg"))
        page = self.client.get("/profile/").content.decode()
        self.assertIn(self.user.photo_url, page)
        # a new photo replaces the old file; removing it shows initials again
        self.client.post("/profile/", {"first_name": "Johann", "last_name": "Kruger", "email": "johann@example.com",
                                       "photo": picture(300, 900, "JPEG")})
        self.user.refresh_from_db()
        self.assertNotEqual(self.user.photo.path, first)
        import os
        self.assertFalse(os.path.exists(first))
        self.client.post("/profile/", {"first_name": "Johann", "last_name": "Kruger", "email": "johann@example.com",
                                       "remove_photo": "on"})
        self.user.refresh_from_db()
        self.assertFalse(self.user.photo)
        self.assertContains(self.client.get("/profile/"), ">JK</span>")

    def test_checks(self):
        r = self.client.post("/profile/", {"first_name": "J", "last_name": "K", "email": "taken@example.com"})
        self.assertContains(r, "Another user already has this email address.")
        r = self.client.post("/profile/", {"first_name": "J", "last_name": "K", "email": "j@example.com",
                                           "photo": SimpleUploadedFile("x.png", b"not a picture")})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(User.objects.get(pk=self.user.pk).photo)
        self.client.logout()
        self.assertEqual(self.client.get(f"/profile/photo/{self.user.pk}/").status_code, 302)  # sign in first
