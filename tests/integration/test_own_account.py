"""As sessões e o e-mail da própria pessoa, com PostgreSQL real."""

import asyncio
import unittest
import uuid

import httpx
import psycopg
from access_support import AURORA, HUGO, unit
from factor_support import FactorTestCase
from invitation_support import PASSWORD, SETTINGS
from mail_support import MemoryMailer, code_for, code_of
from session_support import ANA, FABIO, A, B
from sqlalchemy import text
from test_session_routes import SessionRouteTestCase

from app.access import own_account, recovery, sessions
from app.access.accounts import SignInRefused, TooManyAttempts
from app.access.email_proof import ProofLimit, ProofRefused
from app.access.factors import ProofNeeded
from app.access.own_account import EmailTaken, SameEmail
from app.access.sessions import SessionIncomplete, Step
from app.config import AdminDatabase
from app.jobs.mail import deliver

NEW = "ana.nova@demo.example"


class OwnAccountTestCase(FactorTestCase):
    factor_required = False

    async def ask(self, token: str, email: str = NEW) -> str:
        """Pede a troca e devolve o código que chegaria ao endereço novo. Vazio se nada fosse enviado."""
        await own_account.request_change(self.database, SETTINGS, token, email)
        return await code_for(self.worker, self.latest("change_email"))

    def latest(self, kind: str) -> uuid.UUID:
        return self.value("SELECT id FROM outgoing_emails WHERE kind = %s ORDER BY id DESC LIMIT 1", kind)

    async def confirm(self, token: str, code: str):
        return await own_account.confirm_change(self.database, SETTINGS, token, code)

    def forget_the_minute(self) -> None:
        self.query("UPDATE outgoing_emails SET created_at = created_at - interval '2 minutes'")

    def account_events(self, person=ANA) -> list[str]:
        return [
            row[0] for row in self.query("SELECT action FROM account_events WHERE user_id = %s ORDER BY id", person)
        ]


class OwnSessionsTests(OwnAccountTestCase):
    async def test_person_sees_and_ends_their_own(self):
        here, there, choosing = await self.enter(FABIO, A), await self.enter(FABIO, B), await self.enter(FABIO)
        await self.enter(ANA)
        listed = await own_account.list_sessions(self.database, SETTINGS, here)
        self.assertEqual([row.this_one for row in listed], [True, False, False])
        self.assertEqual({row.company and row.company.split()[0] for row in listed}, {"Peças", "Casa", None})
        other = next(row for row in listed if row.company and not row.this_one)
        self.assertTrue(await own_account.end_session(self.database, SETTINGS, here, other.session_id))
        self.assertFalse(await own_account.end_session(self.database, SETTINGS, here, other.session_id))
        self.assertEqual(await self.steps(here, there, choosing), [Step.READY, Step.ENDED, Step.COMPANY])
        self.assertIn("session.closed", self.account_events(FABIO))

    async def test_nobody_ends_the_session_of_someone_else(self):
        mine, theirs = await self.enter(ANA), await self.enter(HUGO)
        listed = {row.session_id for row in await own_account.list_sessions(self.database, SETTINGS, mine)}
        for target in {row[0] for row in self.query("SELECT id FROM sessions")} - listed | {uuid.uuid4()} | listed:
            # Inclusive a própria: sair deste navegador é outra operação, que também apaga o cookie.
            self.assertFalse(await own_account.end_session(self.database, SETTINGS, mine, target))
        self.assertEqual(await self.steps(mine, theirs), [Step.READY, Step.READY])

    async def test_expired_sessions_are_not_shown(self):
        old, here = await self.enter(ANA), await self.enter(ANA)
        self.age(old, idle=31, total=40)
        self.assertEqual(len(await own_account.list_sessions(self.database, SETTINGS, here)), 1)
        self.assertEqual(len(await own_account.list_sessions(self.database, SETTINGS, old)), 0)
        with self.assertRaises(SessionIncomplete):
            await own_account.end_session(self.database, SETTINGS, old, uuid.uuid4())


class EmailChangeTests(OwnAccountTestCase):
    async def test_old_address_works_until_the_new_one_is_proven(self):
        here, elsewhere = await self.enter(ANA), await self.enter(ANA)
        code = await self.ask(here)
        self.assertEqual(self.email(ANA), "ana@demo.example")
        self.assertEqual((await own_account.pending_change(self.database, ANA))[0], NEW)
        await recovery.request_reset(self.database, "ana@demo.example")  # um link antigo, que não pode sobreviver
        opened = await self.confirm(here, code)
        self.assertEqual((opened.step, self.email(ANA)), (Step.READY, NEW))
        self.assertEqual(await self.steps(here, elsewhere, opened.token), [Step.NONE, Step.ENDED, Step.READY])
        self.assertEqual(
            self.value(
                "SELECT count(*) FROM outgoing_emails WHERE closed_at IS NULL AND kind IN ('reset', 'change_email')"
            ),
            0,
        )
        self.assertIsNone(await own_account.pending_change(self.database, ANA))
        self.assertEqual(self.account_events()[-2:], ["session.revoked", "email.changed"])

        mailer = MemoryMailer()
        await deliver(self.worker, mailer, "http://bling-ai.localhost:8000", self.latest("email_changed"), last=False)
        self.assertEqual(
            (mailer.sent[0].to, code_of(mailer.sent[0]) if mailer.sent[0].link else ""), ("ana@demo.example", "")
        )
        self.assertNotIn(NEW, " ".join(mailer.sent[0].paragraphs))

        with self.assertRaises(SignInRefused):
            await sessions.open_session(self.database, SETTINGS, "ana@demo.example", PASSWORD)
        self.forget_the_wait()
        self.assertEqual((await sessions.open_session(self.database, SETTINGS, NEW, PASSWORD)).step, Step.READY)

    async def test_link_works_once_and_only_for_its_owner(self):
        here, other = await self.enter(ANA), await self.enter(HUGO)
        code = await self.ask(here)
        for token, typed in ((other, code), (here, "x" * 43), (here, "curto")):
            with self.subTest(typed=typed[:5]), self.assertRaises(ProofRefused) as caught:
                await self.confirm(token, typed)
            self.assertFalse(caught.exception.expired)
        results = await asyncio.gather(self.confirm(here, code), self.confirm(here, code), return_exceptions=True)
        self.assertEqual(len([result for result in results if isinstance(result, Exception)]), 1, results)
        self.assertEqual(self.account_events().count("email.changed"), 1)

    async def test_cancelled_replaced_and_expired(self):
        here = await self.enter(ANA)
        first = await self.ask(here)
        with self.assertRaises(TooManyAttempts):
            await self.ask(here, "outra@demo.example")
        self.forget_the_minute()
        second = await self.ask(here, "outra@demo.example")
        for expected in (True, False):
            self.assertIs(await own_account.cancel_change(self.database, SETTINGS, here), expected)
        self.assertIsNone(await own_account.pending_change(self.database, ANA))
        self.forget_the_minute()
        third = await self.ask(here)
        self.query(
            "UPDATE outgoing_emails SET created_at = created_at - interval '2 days', "
            "expires_at = clock_timestamp() - interval '1 second' WHERE kind = 'change_email' AND closed_at IS NULL"
        )
        for code in (first, second, third):
            with self.assertRaises(ProofRefused) as caught:
                await self.confirm(here, code)
            self.assertTrue(caught.exception.expired)
        self.assertEqual(self.email(ANA), "ana@demo.example")

    async def test_address_of_another_account(self):
        here = await self.enter(ANA)
        # O pedido é aceito como os outros, e a mensagem não sai: ninguém descobre quem tem conta aqui.
        self.assertEqual(await self.ask(here, " HUGO@demo.example "), "")
        self.assertEqual((await own_account.pending_change(self.database, ANA))[0], "hugo@demo.example")
        self.forget_the_minute()
        code = await self.ask(here)
        self.query("INSERT INTO users (name, email) VALUES ('Outra Pessoa', %s)", NEW)
        with self.assertRaises(EmailTaken):
            await self.confirm(here, code)
        self.assertEqual((self.email(ANA), await self.step(here)), ("ana@demo.example", Step.READY))
        self.assertEqual(self.value("SELECT count(*) FROM outgoing_emails WHERE kind = 'email_changed'"), 0)

    async def test_two_accounts_want_the_same_address(self):
        ana, hugo = await self.enter(ANA), await self.enter(HUGO)
        codes = [await self.ask(token, "comum@demo.example") for token in (ana, hugo)]
        results = await asyncio.gather(
            self.confirm(ana, codes[0]), self.confirm(hugo, codes[1]), return_exceptions=True
        )
        self.assertEqual([type(result) for result in results if isinstance(result, Exception)], [EmailTaken])
        self.assertEqual(self.value("SELECT count(*) FROM users WHERE email = 'comum@demo.example'"), 1)

    async def test_what_is_refused_before_anything_is_sent(self):
        here = await self.enter(ANA)
        with self.assertRaises(SameEmail):
            await self.ask(here, "ANA@demo.example")
        self.age(here, total=11)
        with self.assertRaises(ProofNeeded):
            await self.ask(here)
        with self.assertRaises(SessionIncomplete):
            await self.ask("x" * 43)
        self.assertEqual(self.value("SELECT count(*) FROM outgoing_emails"), 0)

    async def test_daily_limit(self):
        here = await self.enter(ANA)
        for number in range(10):
            await self.ask(here, f"nova{number}@demo.example")
            self.forget_the_minute()
        with self.assertRaises(ProofLimit):
            await self.ask(here)

    async def test_requests_do_not_spend_the_invitations_of_the_address(self):
        here = await self.enter(ANA)
        for _ in range(10):
            await self.ask(here)
            self.forget_the_minute()
        issued = await self.issue(NEW)
        self.assertEqual(self.value("SELECT count(*) FROM outgoing_emails WHERE invitation_id = %s", issued.id), 1)
        # Dois endereços, um pedido: a cota do endereço vale para quem quer que peça.
        with self.assertRaises(ProofLimit):
            await self.ask(await self.enter(HUGO))

    async def test_cancelling_after_the_change_was_confirmed_elsewhere(self):
        """O cancelamento esperava a vez enquanto o outro aparelho confirmava."""
        here, phone = await self.enter(ANA), await self.enter(ANA)
        code = await self.ask(here)
        with psycopg.connect(**self.settings(AdminDatabase).connection("testes")) as busy:
            busy.execute("SELECT FROM users WHERE id = %s FOR UPDATE", [ANA])
            confirming = asyncio.create_task(self.confirm(here, code))
            await asyncio.sleep(0.3)
            cancelling = asyncio.create_task(own_account.cancel_change(self.database, SETTINGS, phone))
            await asyncio.sleep(0.3)
        await confirming
        with self.assertRaises(SessionIncomplete):
            await cancelling
        self.assertEqual(self.email(ANA), NEW)

    async def test_protected_account_needs_the_factor_recently(self):
        await self.enroll(FABIO, await self.enter(FABIO, A))
        self.lose_the_wait()
        opened = await self.open_session(FABIO)
        self.assertEqual(opened.step, Step.SECOND_FACTOR)
        with self.assertRaises(SessionIncomplete):
            await self.ask(opened.token)
        token = await self.enter_with_factor(FABIO, A)
        code = await self.ask(token, "fabio.novo@demo.example")
        changed = await self.confirm(token, code)
        self.assertEqual((changed.step, self.email(FABIO)), (Step.READY, "fabio.novo@demo.example"))
        # O fator continua sendo pedido, agora com o endereço novo.
        self.assertEqual((await self.open_session(FABIO)).step, Step.SECOND_FACTOR)


class OwnAccountRouteTests(SessionRouteTestCase):
    def refused_without_change(self, answer: httpx.Response, status_code: int, reason: str) -> None:
        self.refused(answer, status_code, reason)
        self.assertEqual(self.email(ANA), "ana@demo.example")

    async def test_whole_path_through_the_routes(self):
        owner, phone = await self.signed_in(), await self.signed_in()
        listed = (await owner.get("/sessao/abertas")).json()
        self.assertEqual([(item["esta"], item["completa"]) for item in listed], [(True, True), (False, True)])
        for secret in (owner.code, phone.code):
            self.assertNotIn(secret, str(listed))
        self.assertEqual((await owner.get("/sessao/novo-email")).json(), {"email": None, "valido_ate": None})
        self.refused_without_change(
            await owner.post("/sessao/novo-email", email="ana@demo.example"), 422, "senha_recusada"
        )
        taken = await owner.post("/sessao/novo-email", email="hugo@demo.example")
        self.query("UPDATE outgoing_emails SET created_at = created_at - interval '2 minutes'")
        asked = await owner.post("/sessao/novo-email", email=NEW)
        self.assertEqual((taken.status_code, taken.json()), (asked.status_code, asked.json()))
        self.assertEqual((await owner.get("/sessao/novo-email")).json()["email"], NEW)
        self.refused_without_change(
            await owner.post("/sessao/novo-email/confirmacao", codigo="x" * 43), 403, "link_recusado"
        )
        message = self.value("SELECT id FROM outgoing_emails WHERE kind = 'change_email' AND closed_at IS NULL")
        done = await owner.post("/sessao/novo-email/confirmacao", codigo=await code_for(self.worker, message))
        self.assertEqual((done.status_code, done.json()), (200, {"etapa": "pronta"}), done.text)
        self.assertEqual((await owner.get("/sessao")).json()["email"], NEW)
        self.refused(await phone.get("/sessao"), 401, "sessao_encerrada")

    async def test_cancelling_and_ending_another_session(self):
        owner, phone = await self.signed_in(), await self.signed_in()
        await owner.post("/sessao/novo-email", email=NEW)
        self.assertEqual((await owner.post("/sessao/novo-email/cancelamento")).json(), {"resultado": "cancelado"})
        self.assertIsNone((await owner.get("/sessao/novo-email")).json()["email"])
        other = next(item["id"] for item in (await owner.get("/sessao/abertas")).json() if not item["esta"])
        for expected in (True, False):
            answer = await owner.post(f"/sessao/abertas/{other}/encerramento")
            self.assertEqual(answer.json(), {"encerrada": expected})
        self.refused(await phone.get("/sessao"), 401, "sessao_encerrada")

    async def test_an_administrator_has_no_way_to_change_the_address_of_someone(self):
        admin = await self.signed_in(HUGO)
        version = self.value(
            "SELECT updated_at FROM company_memberships WHERE user_id = %s AND company_id = %s", FABIO, A
        )
        answer = await admin.post(
            f"/equipe/pessoas/{FABIO}/acesso",
            versao=version.isoformat(),
            perfil="seller",
            unidades=[str(unit(AURORA, "Norte"))],
            custos=False,
            curadoria=False,
            email="desvio@demo.example",
        )
        self.assertEqual((answer.status_code, answer.json()["email"]), (200, self.email(FABIO)))
        self.assertNotEqual(self.email(FABIO), "desvio@demo.example")
        with self.assertRaisesRegex(Exception, "permiss"):
            async with self.raw(HUGO, A) as session:
                await session.execute(text("UPDATE users SET email = 'desvio@demo.example'"))


if __name__ == "__main__":
    unittest.main()
