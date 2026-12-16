"""Mail settings: port 465 uses SSL (never TLS), and sending gives up after a timeout instead of hanging."""
import importlib
import os
from unittest import mock

from django.test import SimpleTestCase


def load(**values):
    import insight_site.settings as s
    with mock.patch.dict(os.environ, values):
        return importlib.reload(s)


class MailSettingsTests(SimpleTestCase):
    def tearDown(self):
        load()

    def test_port_465_uses_ssl_even_when_tls_is_ticked(self):
        s = load(EMAIL_PORT="465", EMAIL_USE_TLS="1")
        self.assertTrue(s.EMAIL_USE_SSL)
        self.assertFalse(s.EMAIL_USE_TLS)

    def test_port_587_uses_tls(self):
        s = load(EMAIL_PORT="587", EMAIL_USE_TLS="1")
        self.assertFalse(s.EMAIL_USE_SSL)
        self.assertTrue(s.EMAIL_USE_TLS)

    def test_there_is_a_timeout(self):
        self.assertEqual(load().EMAIL_TIMEOUT, 30)
