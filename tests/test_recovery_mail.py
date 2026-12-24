"""O que as mensagens e a página da recuperação dizem, sem banco."""

import unittest
from datetime import UTC, datetime

from app.access.origins import origin_of
from app.mail import Mail, compose

URL = "http://bling-ai.localhost:8000"


def message(kind: str, token: str = "") -> Mail:
    expires_at = datetime(2026, 12, 24, 15, tzinfo=UTC)
    return compose(
        kind,
        "ana@demo.example",
        public_url=URL,
        token=token,
        expires_at=expires_at,
        company=None,
        requested_at=expires_at,
    )


class MessageTests(unittest.TestCase):
    def test_reset_link_goes_after_the_hash_and_says_how_long_it_lasts(self):
        mail = message("reset", "codigo")
        self.assertEqual(mail.link, f"{URL}/redefinir-senha#codigo")
        self.assertIn("uma vez", " ".join(mail.paragraphs))
        self.assertNotIn("codigo", repr(mail))

    def test_notices_have_no_link(self):
        """Quem recebe um aviso com link aprende a clicar em avisos falsos."""
        for kind in ("password_changed", "password_locked", "factor_locked"):
            mail = message(kind)
            with self.subTest(kind):
                self.assertFalse(mail.link)
                self.assertNotIn("http", " ".join(mail.paragraphs))


class OriginTests(unittest.TestCase):
    def test_only_what_identifies_a_place(self):
        for host in (None, "", "testclient", "127.0.0.1", "127.8.8.8", "::1", "::ffff:127.0.0.1", "0.0.0.0"):  # noqa: S104
            with self.subTest(host):
                self.assertIsNone(origin_of(host))
        self.assertEqual(origin_of("203.0.113.7"), "203.0.113.7")
        self.assertEqual(origin_of("::ffff:203.0.113.7"), "203.0.113.7")
        self.assertEqual(origin_of("2001:db8:1:2:3::4"), "2001:db8:1:2::/64")


if __name__ == "__main__":
    unittest.main()
