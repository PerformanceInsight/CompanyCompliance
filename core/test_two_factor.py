"""Two-factor sign-in: authenticator app, backup codes, passkeys, remember this computer, lockout, required."""
import base64
import hashlib
import json
import os
import struct

import cbor2
import pyotp
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from django.db import connection
from django_tenants.test.cases import TenantTestCase
from django_tenants.utils import schema_context, tenant_context

from access.models import UserGroup
from access.setup import create_default_groups_and_roles
from accounts.models import Account, AccountMembership, Passkey, SecurityEvent, TOTPDevice, User
from accounts.testing import subscribe
from core import two_factor


def b64u(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class SoftwarePasskey:
    """A passkey in Python (like a phone or laptop would make), for the tests."""

    def __init__(self):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.credential_id = os.urandom(16)
        self.count = 0

    def _cose(self):
        nums = self.key.public_key().public_numbers()
        return cbor2.dumps({1: 2, 3: -7, -1: 1, -2: nums.x.to_bytes(32, "big"), -3: nums.y.to_bytes(32, "big")})

    def create(self, options, origin):
        rp_hash = hashlib.sha256(options["rp"]["id"].encode()).digest()
        cred = b"\0" * 16 + struct.pack(">H", len(self.credential_id)) + self.credential_id + self._cose()
        auth_data = rp_hash + bytes([0x45]) + struct.pack(">I", 0) + cred   # user present + verified + cred data
        client = json.dumps({"type": "webauthn.create", "challenge": options["challenge"], "origin": origin}).encode()
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
        return {"id": b64u(self.credential_id), "rawId": b64u(self.credential_id), "type": "public-key",
                "response": {"clientDataJSON": b64u(client), "attestationObject": b64u(att),
                             "transports": ["internal"]}, "clientExtensionResults": {}}

    def get(self, options, origin, rp_id):
        self.count += 1
        auth_data = hashlib.sha256(rp_id.encode()).digest() + bytes([0x05]) + struct.pack(">I", self.count)
        client = json.dumps({"type": "webauthn.get", "challenge": options["challenge"], "origin": origin}).encode()
        sig = self.key.sign(auth_data + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": b64u(self.credential_id), "rawId": b64u(self.credential_id), "type": "public-key",
                "response": {"clientDataJSON": b64u(client), "authenticatorData": b64u(auth_data),
                             "signature": b64u(sig), "userHandle": None}, "clientExtensionResults": {}}


class TwoFactorTests(TenantTestCase):
    @classmethod
    def setup_tenant(cls, tenant):
        tenant.name = "Two Factor Account"

    def setUp(self):
        super().setUp()
        subscribe(self.tenant)
        from axes.models import AccessAttempt
        with schema_context("public"):
            AccessAttempt.objects.all().delete()
            self.pat = User.objects.create_user("pat", "pat@example.com", "Pat-pass-1234", first_name="Pat")
            AccountMembership.objects.create(user=self.pat, account=self.tenant)
            self.boss = User.objects.create_user("boss", "boss@example.com", "Boss-pass-1234", is_staff=True)
            AccountMembership.objects.create(user=self.boss, account=self.tenant)
        with tenant_context(self.tenant):
            create_default_groups_and_roles()
            UserGroup.objects.get(name="Administrators").members.add(self.boss)
        connection.set_schema_to_public()

    # helpers
    def password(self, username="pat", password="Pat-pass-1234", client=None):
        connection.set_schema_to_public()
        return (client or self.client).post("/login/", {"username": username, "password": password})

    def give_app(self, user):
        secret = pyotp.random_base32()
        with schema_context("public"):
            TOTPDevice.objects.create(user=user, secret=secret, confirmed=True)
        return pyotp.TOTP(secret)

    def signed_in(self, client=None):
        connection.set_schema_to_public()
        return (client or self.client).get("/profile/").status_code == 200

    def events(self, **kw):
        with schema_context("public"):
            return list(SecurityEvent.objects.filter(**kw).order_by("id").values_list("event", "detail"))

    # ------------------------------------------------------------ authenticator app

    def test_set_up_the_app_from_my_profile(self):
        connection.set_schema_to_public()
        self.client.force_login(self.pat)
        self.assertContains(self.client.get("/profile/"), "/profile/two-factor/")
        page = self.client.get("/profile/two-factor/app/")
        self.assertContains(page, "<svg")                                   # the QR code
        secret = self.client.session[two_factor.SETUP_SECRET]
        r = self.client.post("/profile/two-factor/app/", {"code": "000000"})
        self.assertContains(r, "That code is not right")
        r = self.client.post("/profile/two-factor/app/", {"code": pyotp.TOTP(secret).now()})
        self.assertRedirects(r, "/profile/two-factor/", fetch_redirect_response=False)
        page = self.client.get("/profile/two-factor/")
        self.assertContains(page, "Your Backup Codes")                      # shown once
        self.assertNotContains(self.client.get("/profile/two-factor/"), "Your Backup Codes")
        with schema_context("public"):
            self.assertTrue(User.objects.get(pk=self.pat.pk).has_two_factor)
            self.assertEqual(self.pat.backup_codes.count(), 10)
        self.assertIn(("2fa_added", "Authenticator app"), self.events())

    def test_sign_in_needs_the_code_and_a_code_works_once(self):
        totp = self.give_app(self.pat)
        r = self.password()
        self.assertRedirects(r, "/login/code/", fetch_redirect_response=False)
        self.assertFalse(self.signed_in())                                  # not yet
        r = self.client.post("/login/code/", {"code": "123456"})
        self.assertContains(r, "That code is not right")
        code = totp.now()
        r = self.client.post("/login/code/", {"code": code})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(self.signed_in())
        self.assertIn(("signed_in", "With the authenticator app"), self.events())
        self.assertIn(("wrong_code", ""), self.events())
        # the same code again (someone looking over the shoulder) is refused
        other = self.client_class()
        self.password(client=other)
        self.assertContains(other.post("/login/code/", {"code": code}), "That code is not right")

    def test_backup_code_works_once(self):
        self.give_app(self.pat)
        with schema_context("public"):
            codes = two_factor.make_backup_codes(self.pat)
        self.password()
        self.assertEqual(self.client.post("/login/code/", {"code": codes[0].upper()}).status_code, 302)
        self.assertIn(("backup_code_used", "9 left"), self.events())
        self.client.logout()
        self.password()
        self.assertContains(self.client.post("/login/code/", {"code": codes[0]}), "That code is not right")

    def test_wrong_codes_count_towards_the_lockout(self):
        self.give_app(self.pat)
        self.password()
        for n in range(4):
            self.client.post("/login/code/", {"code": f"00000{n}"})
        r = self.client.post("/login/code/", {"code": "000009"})
        self.assertEqual(r.status_code, 429)
        self.assertEqual(self.password().status_code, 429)                 # the right password is refused too

    def test_remember_this_computer_until_two_factor_changes(self):
        totp = self.give_app(self.pat)
        self.password()
        self.client.post("/login/code/", {"code": totp.now(), "remember": "on"})
        self.client.post("/logout/")          # signing out keeps the browser's "remember" cookie
        r = self.password()
        self.assertNotEqual(r.url, "/login/code/")                          # remembered: straight in
        self.assertIn(("signed_in", "This computer is remembered"), self.events())
        self.client.post("/logout/")
        with schema_context("public"):
            two_factor.reset_two_factor(User.objects.get(pk=self.pat.pk), self.boss)
            self.give_app(self.pat)
        self.assertRedirects(self.password(), "/login/code/", fetch_redirect_response=False)   # no longer counts

    # ------------------------------------------------------------ passkeys

    def test_add_a_passkey_and_sign_in_with_it(self):
        key = SoftwarePasskey()
        connection.set_schema_to_public()
        self.client.force_login(self.pat)
        host = "testserver"
        options = self.client.get("/profile/two-factor/passkey/options/", HTTP_HOST=host).json()
        self.assertEqual(options["rp"]["id"], host)
        r = self.client.post("/profile/two-factor/passkey/add/", json.dumps(
            {"credential": key.create(options, f"http://{host}"), "name": "Test Laptop"}),
            content_type="application/json", HTTP_HOST=host)
        self.assertEqual(r.status_code, 200, r.content)
        with schema_context("public"):
            self.assertEqual(Passkey.objects.get(user=self.pat).name, "Test Laptop")
        self.client.logout()
        self.assertRedirects(self.password(), "/login/code/", fetch_redirect_response=False)
        self.assertContains(self.client.get("/login/code/"), "Use My Passkey")
        options = self.client.get("/login/passkey/options/", HTTP_HOST=host).json()
        r = self.client.post("/login/passkey/", json.dumps({"credential": key.get(options, f"http://{host}", host)}),
                             content_type="application/json", HTTP_HOST=host)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(self.signed_in())
        self.assertIn(("signed_in", "With passkey 'Test Laptop'"), self.events())

    def test_a_passkey_from_another_key_is_refused(self):
        key, stranger = SoftwarePasskey(), SoftwarePasskey()
        connection.set_schema_to_public()
        self.client.force_login(self.pat)
        options = self.client.get("/profile/two-factor/passkey/options/").json()
        self.client.post("/profile/two-factor/passkey/add/", json.dumps(
            {"credential": key.create(options, "http://testserver"), "name": "Mine"}), content_type="application/json")
        self.client.logout()
        self.password()
        options = self.client.get("/login/passkey/options/").json()
        stranger.credential_id = key.credential_id                         # same id, wrong private key
        r = self.client.post("/login/passkey/", json.dumps(
            {"credential": stranger.get(options, "http://testserver", "testserver")}), content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertFalse(self.signed_in())

    # ------------------------------------------------------------ required, reset, Setup sign-in

    def test_required_by_the_account_means_set_it_up_first(self):
        with schema_context("public"):
            Account.objects.filter(pk=self.tenant.pk).update(two_factor=Account.TWO_FACTOR_REQUIRED)
        self.password()
        connection.set_schema_to_public()
        r = self.client.get("/account/")
        self.assertRedirects(r, "/profile/two-factor/", fetch_redirect_response=False)
        self.assertEqual(self.client.get("/profile/two-factor/app/").status_code, 200)   # setup pages are open

    def test_account_administrator_sets_policy_and_resets_a_lost_phone(self):
        self.give_app(self.pat)
        self.give_app(self.boss)              # once required, the administrator needs it too
        connection.set_schema_to_public()
        self.client.force_login(self.boss)
        self.client.post("/account/set/", {"schema": self.tenant.schema_name})
        page = self.client.get("/admin/security/")
        self.assertContains(page, "Two-Factor Sign-In")
        self.client.post("/admin/security/two-factor/", {"two_factor": "required"})
        with schema_context("public"):
            self.assertEqual(Account.objects.get(pk=self.tenant.pk).two_factor, "required")
        from django_tenants.utils import tenant_context
        from org.models import Person
        with tenant_context(self.tenant):
            person = Person.objects.create(user=self.pat, first_name="Pat")
        connection.set_schema_to_public()
        self.assertContains(self.client.get(f"/admin/people/{person.pk}/"), "Reset Two-Factor")
        self.client.post(f"/admin/users/{self.pat.pk}/reset-two-factor/")
        with schema_context("public"):
            self.assertFalse(User.objects.get(pk=self.pat.pk).has_two_factor)
        self.assertIn(("2fa_reset", "By boss"), self.events())

    def test_setup_sign_in_page_goes_to_the_app_sign_in(self):
        connection.set_schema_to_public()
        r = self.client.get("/setup/login/?next=/setup/")
        self.assertRedirects(r, "/login/?next=/setup/", fetch_redirect_response=False)

    def test_removing_the_app_needs_the_password(self):
        self.give_app(self.pat)
        connection.set_schema_to_public()
        self.client.force_login(self.pat)
        self.assertContains(self.client.post("/profile/two-factor/app/remove/", {"password": "nope"}),
                            "That is not your password")
        self.client.post("/profile/two-factor/app/remove/", {"password": "Pat-pass-1234"})
        with schema_context("public"):
            self.assertFalse(User.objects.get(pk=self.pat.pk).has_two_factor)
