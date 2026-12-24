"""Mensagens, configuração e respostas de um servidor de e-mail, sem nenhuma rede."""

import smtplib
import unittest
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

from isolation import block_external_access

from app.config import MailConfigurationError, MailSettings, load_mail_settings
from app.mail import DeliveryFailed, DeliveryRefused, Mail, SmtpMailer, as_message, compose

block_external_access()

CODE = "x" * 43
UNTIL = datetime(2026, 12, 25, 2, 30, tzinfo=UTC)
REAL = {
    "APP_ENV": "production",
    "MAIL_HOST": "smtp.provedor.example",
    "MAIL_PORT": "587",
    "MAIL_SECURITY": "starttls",
    "MAIL_USER": "envio",
    "MAIL_PASSWORD": "segredo-ficticio",
    "MAIL_SENDER": "nao-responda@loja.test",
}


def message(
    kind: str = "invitation", company: str | None = "Loja <b>Modelo</b>", to: str = "iara@demo.example"
) -> Mail:
    return compose(kind, to, public_url="https://loja.test", token=CODE, expires_at=UNTIL, company=company)


class MessageTests(unittest.TestCase):
    def test_link_carries_the_code_after_the_hash_sign(self):
        """Depois do "#", o navegador não envia o código ao servidor."""
        for kind, page in (("invitation", "convite"), ("verify", "confirmar-email")):
            mail = message(kind)
            with self.subTest(kind=kind):
                self.assertEqual(mail.link, f"https://loja.test/{page}#{CODE}")
                self.assertIn("24/12/2026 às 23:30", "".join(mail.paragraphs))  # no horário da empresa
                for secret in (CODE, "iara", "Modelo"):
                    self.assertNotIn(secret, repr(mail))
        with self.assertRaises(ValueError):
            message("outra")

    def test_names_are_text_and_nothing_is_loaded_from_outside(self):
        sent = as_message(message(), "nao-responda@loja.test")
        text, html = (part.get_content() for part in sent.iter_parts())
        self.assertIn("Loja <b>Modelo</b>", text)
        self.assertIn("Loja &lt;b&gt;Modelo&lt;/b&gt;", html)
        self.assertNotRegex(html, "<img|<script|<link|src=")
        self.assertIn(f"/convite#{CODE}", text)
        self.assertNotIn(CODE, str(sent["Subject"]) + str(sent["To"]))

    def test_message_without_a_link(self):
        sent = as_message(Mail("iara@demo.example", "Aviso", ("Sua senha mudou.",)), "nao-responda@loja.test")
        self.assertEqual([part.get_content_type() for part in sent.iter_parts()], ["text/plain", "text/html"])
        self.assertNotIn("href", sent.as_string())


class SettingsTests(unittest.TestCase):
    def load(self, **variables: str) -> MailSettings:
        with patch.dict("os.environ", variables, clear=True):
            return load_mail_settings(None)

    def test_development_only_uses_the_local_simulator(self):
        standard = self.load()
        self.assertEqual((standard.host, standard.port, standard.simulated), ("127.0.0.1", 1025, True))
        for changes in (
            {"MAIL_HOST": "smtp.provedor.example"},
            {"MAIL_USER": "envio"},
            {"MAIL_PASSWORD": "segredo-ficticio"},
            {"APP_ENV": "test", "MAIL_HOST": "10.0.0.5"},
        ):
            with self.subTest(changes=changes), self.assertRaisesRegex(MailConfigurationError, "simulador") as caught:
                self.load(**changes)
            self.assertNotRegex(str(caught.exception), "provedor|segredo|10.0")

    def test_production_refuses_the_simulator_and_anything_incomplete(self):
        self.assertFalse(self.load(**REAL).simulated)
        for changes in (
            {"MAIL_HOST": "127.0.0.1"},
            {"MAIL_SECURITY": "none"},
            {"MAIL_USER": ""},
            {"MAIL_PASSWORD": ""},
            {"MAIL_SENDER": "nao-responda@bling-ai.example"},
        ):
            with self.subTest(changes=changes), self.assertRaisesRegex(MailConfigurationError, "em produção") as caught:
                self.load(**REAL | changes)
            self.assertNotIn("segredo", str(caught.exception))
        with self.assertRaises(MailConfigurationError):
            self.load(APP_ENV="production")

    def test_invalid_value_is_named_and_not_repeated(self):
        for name, value in (
            ("MAIL_SENDER", "sem-arroba"),
            ("MAIL_SENDER", "a@b.test\nBcc: x@y.test"),
            ("MAIL_PORT", "abc"),
        ):
            with self.subTest(name=name), self.assertRaisesRegex(MailConfigurationError, name) as caught:
                self.load(**{name: value})
            self.assertNotIn(value, str(caught.exception))
        self.assertNotIn("segredo", repr(self.load(**REAL)))


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.server = MagicMock()
        self.server.__enter__.return_value = self.server
        for name in ("SMTP", "SMTP_SSL"):
            replaced = patch.object(smtplib, name, return_value=self.server)
            setattr(self, name.lower(), replaced.start())
            self.addCleanup(replaced.stop)

    async def send(self, to: str = "iara@demo.example", **variables: str) -> None:
        with patch.dict("os.environ", variables, clear=True):
            settings = load_mail_settings(None)
        await SmtpMailer(settings).send(message(to=to))

    async def test_simulator_only_receives_fictitious_addresses(self):
        await self.send()
        self.assertEqual(self.server.send_message.call_args.args[0]["To"], "iara@demo.example")
        for address in ("pessoa@empresa.com.br", "x@example.com", "x@exemplo-example", "x@demo.example.org"):
            with self.subTest(address=address), self.assertRaisesRegex(DeliveryRefused, "example"):
                await self.send(address)
        self.assertEqual(self.server.send_message.call_count, 1)

    async def test_each_answer_says_if_it_is_worth_trying_again(self):
        address = "iara@demo.example"
        for failure, expected in (
            (smtplib.SMTPRecipientsRefused({address: (550, b"iara nao existe")}), DeliveryRefused),
            (smtplib.SMTPRecipientsRefused({address: (451, b"iara, mais tarde")}), DeliveryFailed),
            (smtplib.SMTPDataError(554, b"iara recusada"), DeliveryRefused),
            (smtplib.SMTPDataError(421, b"ocupado"), DeliveryFailed),
            (smtplib.SMTPNotSupportedError("iara"), DeliveryRefused),
            (smtplib.SMTPAuthenticationError(535, b"segredo-ficticio"), DeliveryFailed),
            (smtplib.SMTPServerDisconnected("iara"), DeliveryFailed),
            (TimeoutError("iara"), DeliveryFailed),
            (ConnectionRefusedError("iara"), DeliveryFailed),
        ):
            self.server.send_message.side_effect = failure
            with self.subTest(failure=type(failure).__name__), self.assertRaises(expected) as caught:
                await self.send()
            self.assertNotRegex(str(caught.exception), "iara|segredo")
            self.assertTrue(caught.exception.__suppress_context__)

    async def test_real_provider_uses_encryption_before_the_password(self):
        await self.send("pessoa@empresa.com.br", **REAL)
        names = [name for name, *_ in self.server.method_calls]
        self.assertLess(names.index("starttls"), names.index("login"))
        self.server.reset_mock()
        await self.send("pessoa@empresa.com.br", **REAL | {"MAIL_SECURITY": "tls", "MAIL_PORT": "465"})
        self.smtp_ssl.assert_called_once()
        self.server.starttls.assert_not_called()

    async def test_connection_is_closed_when_the_password_is_refused(self):
        self.server.login.side_effect = smtplib.SMTPAuthenticationError(535, b"x")
        with self.assertRaises(DeliveryFailed):
            await self.send("pessoa@empresa.com.br", **REAL)
        self.server.close.assert_called_once()
        self.server.send_message.assert_not_called()


if __name__ == "__main__":
    unittest.main()
