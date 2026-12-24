"""Redefinir e trocar a senha, o teto de cem recusas e a perda do aparelho. Ninguém fica preso nem entra de graça."""

import asyncio
import unittest
import uuid
from unittest.mock import patch

from access_support import ANA, BRUNO, FABIO, A
from factor_support import FactorTestCase
from invitation_support import NEW_PASSWORD, PASSWORD
from mail_support import PUBLIC_URL, MemoryMailer, code_for, code_of
from session_support import SETTINGS
from sqlalchemy import text

from app.access import factors, passwords, recovery, sessions
from app.access.accounts import SignInRefused, TooManyAttempts
from app.access.email_proof import request_proof
from app.access.factors import CodeAlreadyUsed, FactorRefused, present
from app.access.passwords import PasswordRejected
from app.access.recovery import FactorRequired, ResetRefused
from app.access.sessions import Step
from app.access.tokens import new_token
from app.jobs.mail import deliver


class RecoveryTestCase(FactorTestCase):
    async def ask(self, person: uuid.UUID) -> uuid.UUID | None:
        await recovery.request_reset(self.database, self.email(person))
        return self.value("SELECT max(id::text)::uuid FROM outgoing_emails WHERE kind = 'reset' AND closed_at IS NULL")

    async def link(self, person: uuid.UUID) -> str:
        self.query("UPDATE outgoing_emails SET created_at = created_at - interval '61 seconds'")
        await recovery.request_reset(self.database, self.email(person))
        message = self.value(
            "SELECT id FROM outgoing_emails WHERE kind = 'reset' AND closed_at IS NULL AND user_id = %s", person
        )
        return await code_for(self.worker, message)

    async def reset(self, code: str, typed: str = "", password: str = NEW_PASSWORD, database=None) -> None:
        await recovery.reset_password(database or self.database, SETTINGS, code, password, typed)

    async def change(self, token: str, typed: str = "", old: str = PASSWORD, new: str = NEW_PASSWORD):
        current = await self.read(token)
        return await recovery.change_password(self.database, SETTINGS, token, current, old, new, typed)

    async def sign_in(self, person: uuid.UUID, password: str) -> Step:
        self.lose_the_wait()
        return (await sessions.open_session(self.database, SETTINGS, self.email(person), password)).step

    def refusals(self, table: str, person: uuid.UUID, total: int) -> None:
        self.query(f"UPDATE {table} SET consecutive_refusals = %s WHERE user_id = %s", total, person)  # noqa: S608

    def suspended(self, table: str, person: uuid.UUID) -> bool:
        return self.value(f"SELECT suspended_at IS NOT NULL FROM {table} WHERE user_id = %s", person)  # noqa: S608


class ResetTests(RecoveryTestCase):
    factor_required = False

    async def test_link_changes_the_password_and_closes_every_session(self):
        tokens = [await self.enter(FABIO, company) for company in (A, None)]
        others = await self.enter(ANA)
        code = await self.link(FABIO)
        self.assertEqual(await recovery.view_reset(self.database, code), recovery.ResetView(self.email(FABIO), False))
        # Pedir e abrir o link não mudam nada: qualquer pessoa pode pedir para o endereço de outra.
        self.assertEqual(await self.step(tokens[0]), Step.READY)
        with self.assertLogs("app.access", "INFO") as logs:
            await self.reset(code)
        self.assertNotIn(NEW_PASSWORD, "".join(logs.output))
        self.assertEqual(await self.steps(*tokens, others), [Step.ENDED, Step.ENDED, Step.READY])
        self.assertEqual(self.notices(FABIO), ["password_changed"])
        self.assertIn(("password.reset", "succeeded"), self.trail(FABIO))
        with self.assertRaises(SignInRefused):
            await self.sign_in(FABIO, PASSWORD)
        self.assertIs(await self.sign_in(FABIO, NEW_PASSWORD), Step.COMPANY)

    async def test_link_works_once_even_with_two_clicks(self):
        code = await self.link(ANA)
        results = await asyncio.gather(*(self.reset(code) for _ in range(3)), return_exceptions=True)
        self.assertEqual(sum(result is None for result in results), 1, results)
        self.assertTrue(all(result is None or isinstance(result, ResetRefused) for result in results), results)
        with self.assertRaises(ResetRefused) as caught:
            await self.reset(code, password="outra senha bem comprida")
        self.assertTrue(caught.exception.expired)
        self.assertEqual(self.trail(ANA).count(("password.reset", "succeeded")), 1)

    async def test_nobody_learns_who_has_an_account(self):
        """Quem pede recebe sempre None. O que muda fica só no banco e na caixa de entrada."""
        self.query("UPDATE users SET email_verified_at = NULL WHERE id = %s", BRUNO)
        self.query("UPDATE users SET deactivated_at = now() WHERE id = %s", FABIO)
        for address in ("ninguem@demo.example", self.email(BRUNO), self.email(FABIO)):
            with self.subTest(address=address):
                self.assertIsNone(await recovery.request_reset(self.database, address))
        self.assertEqual(self.value("SELECT count(*) FROM outgoing_emails"), 0)
        self.assertIsNone(await recovery.request_reset(self.database, self.email(ANA).upper()))
        self.assertEqual(self.value("SELECT count(*) FROM outgoing_emails WHERE user_id = %s", ANA), 1)

    async def test_requests_have_a_limit_of_their_own(self):
        for _ in range(3):  # no mesmo minuto
            await recovery.request_reset(self.database, self.email(ANA))
        self.assertEqual(self.value("SELECT count(*) FROM outgoing_emails"), 1)
        first = await self.link(ANA)
        for _ in range(12):
            self.query("UPDATE outgoing_emails SET created_at = created_at - interval '61 seconds'")
            await recovery.request_reset(self.database, self.email(ANA))
        self.assertEqual(self.value("SELECT count(*) FROM outgoing_emails"), 10)
        with self.assertRaises(ResetRefused):
            await recovery.view_reset(self.database, first)  # um pedido novo troca o link
        # Um estranho pedindo recuperações não impede a pessoa de comprovar o endereço.
        self.query("UPDATE users SET email_verified_at = NULL WHERE id = %s", ANA)
        await request_proof(self.database, SETTINGS, await self.enter(ANA))
        self.assertEqual(self.value("SELECT count(*) FROM outgoing_emails WHERE kind = 'verify'"), 1)

    async def test_bad_links(self):
        for code in ("", "curto", new_token()[0]):
            with self.subTest(code=code[:5]), self.assertRaises(ResetRefused) as caught:
                await self.reset(code)
            self.assertFalse(caught.exception.expired)
        old = await self.link(ANA)
        self.assertLessEqual(
            self.value("SELECT max(extract(epoch FROM expires_at - created_at)) FROM outgoing_emails"), 3661
        )
        self.query(
            "UPDATE outgoing_emails SET created_at = now() - interval '2 hours', expires_at = now() - interval '1 s'"
        )
        with self.assertRaises(ResetRefused) as caught:
            await self.reset(old)
        self.assertTrue(caught.exception.expired)

    async def test_what_happened_after_the_request_closes_the_link(self):
        changes = {
            "outro endereço": "UPDATE users SET email = 'nova@demo.example' WHERE id = %s",
            "endereço por comprovar": "UPDATE users SET email_verified_at = NULL WHERE id = %s",
            "conta bloqueada": "UPDATE users SET deactivated_at = now() WHERE id = %s",
        }
        for change, statement in changes.items():
            code = await self.link(FABIO)
            self.query(statement, FABIO)
            with self.subTest(change), self.assertRaises(ResetRefused):
                await self.reset(code)
            self.query(
                "UPDATE users SET email = 'fabio@demo.example', deactivated_at = NULL, email_verified_at = now() "
                "WHERE id = %s",
                FABIO,
            )
            self.query("UPDATE users SET email_verified_at = now() WHERE id = %s", FABIO)
        self.assertIs(await self.sign_in(FABIO, PASSWORD), Step.COMPANY)

    async def test_address_changed_while_the_password_was_being_calculated(self):
        code = await self.link(ANA)
        calculate = passwords.hash_password

        async def meanwhile(password: str) -> str:
            self.query("UPDATE users SET email = 'nova@demo.example' WHERE id = %s", ANA)
            return await calculate(password)

        with patch.object(passwords, "hash_password", meanwhile), self.assertRaises(ResetRefused):
            await self.reset(code)
        self.assertNotIn(("password.reset", "succeeded"), self.trail(ANA))

    async def test_message_is_not_sent_when_it_no_longer_makes_sense(self):
        message = await self.ask(ANA)
        self.query("UPDATE users SET email = 'nova@demo.example' WHERE id = %s", ANA)
        self.assertEqual(await code_for(self.worker, message), "")

    async def test_weak_password_costs_nothing(self):
        code = await self.link(ANA)
        for weak in ("curta", "ana@demo.example", "123456789012345"):
            with self.subTest(weak), self.assertRaises(PasswordRejected):
                await self.reset(code, password=weak)
        await self.reset(code)

    async def test_recalculating_is_not_changing(self):
        """O custo do cálculo aumentou: o hash muda ao entrar, sem data de troca, aviso nem trilha."""
        before = self.query("SELECT password_hash, changed_at FROM user_credentials WHERE user_id = %s", ANA)[0]
        with patch.object(passwords, "needs_renewal", lambda _: True):
            await self.sign_in(ANA, PASSWORD)
        after = self.query("SELECT password_hash, changed_at FROM user_credentials WHERE user_id = %s", ANA)[0]
        self.assertNotEqual(before[0], after[0])
        self.assertEqual(before[1], after[1])
        self.assertEqual((self.notices(ANA), [a for a, _ in self.trail(ANA) if a.startswith("password")]), ([], []))

    async def test_notice_does_not_carry_the_password(self):
        await self.reset(await self.link(ANA))
        mailer = MemoryMailer()
        message = self.value("SELECT id FROM outgoing_emails WHERE kind = 'password_changed'")
        await deliver(self.worker, mailer, PUBLIC_URL, message, last=False)
        sent = repr(mailer.sent[0]) + mailer.sent[0].subject + " ".join(mailer.sent[0].paragraphs)
        for secret in (NEW_PASSWORD, PASSWORD, "argon2"):
            self.assertNotIn(secret, sent)
        self.assertEqual(code_of(mailer.sent[0]), "")


class ResetWithFactorTests(RecoveryTestCase):
    async def test_link_alone_is_not_enough(self):
        await self.protected(ANA)
        code = await self.link(ANA)
        self.assertTrue((await recovery.view_reset(self.database, code)).has_factor)
        with self.assertRaises(FactorRequired):
            await self.reset(code)
        with self.assertRaises(FactorRefused):
            await self.reset(code, "12")
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(FactorRefused):
            await self.reset(code, self.wrong(ANA))
        self.assertIn(("password.reset", "denied"), self.trail(ANA))
        self.assertEqual(await self.sign_in(ANA, PASSWORD), Step.SECOND_FACTOR)  # nada mudou
        await self.reset(code, self.code(ANA))
        # O fator continua: a senha nova, sozinha, ainda não entra.
        self.assertEqual(await self.sign_in(ANA, NEW_PASSWORD), Step.SECOND_FACTOR)

    async def test_code_is_used_up(self):
        await self.protected(ANA)
        code = await self.link(ANA)
        typed = self.code(ANA)
        await self.present((await self.open_session(ANA)).token, typed)
        with self.assertRaises(CodeAlreadyUsed):
            await self.reset(code, typed)
        self.counter += 1
        await self.reset(code, self.code(ANA))
        opened = await sessions.open_session(self.database, SETTINGS, self.email(ANA), NEW_PASSWORD)
        with self.assertRaises(CodeAlreadyUsed):
            await self.present(opened.token, self.code(ANA))

    async def test_emergency_code_works_once_and_is_announced(self):
        emergency = (await self.protected(ANA)).recovery_codes
        await self.reset(await self.link(ANA), emergency[0])
        self.assertEqual(self.notices(ANA)[-2:], ["recovery_used", "password_changed"])
        # Trocar a senha fecha links, e não os avisos: este foi pedido na mesma transação e ainda precisa sair.
        self.assertEqual(self.value("SELECT count(*) FROM outgoing_emails WHERE closed_at IS NOT NULL"), 1)
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(FactorRefused):
            await self.reset(await self.link(ANA), emergency[0], "outra senha bem comprida")

    async def test_wrong_codes_make_the_next_one_wait(self):
        await self.protected(ANA)
        code = await self.link(ANA)
        with self.assertLogs("app.access", "WARNING"):
            for _ in range(3):
                with self.assertRaises(FactorRefused):
                    await self.reset(code, self.wrong(ANA))
        with self.assertRaises(TooManyAttempts):
            await self.reset(code, self.code(ANA))
        self.lose_the_wait()
        await self.reset(code, self.code(ANA))

    async def test_factor_enabled_while_the_page_was_open(self):
        code = await self.link(ANA)
        calculate = passwords.hash_password

        async def meanwhile(password: str) -> str:
            result = await calculate(password)
            await self.protected(ANA)
            return result

        with patch.object(passwords, "hash_password", meanwhile), self.assertRaises(FactorRequired):
            await self.reset(code)

    async def test_pending_enrollment_is_forgotten(self):
        """Quem sabia a senha antiga pode ter começado um cadastro com a chave dele."""
        await factors.start(self.database, SETTINGS, (await self.open_session(ANA)).token, ANA)
        await self.reset(await self.link(ANA))
        self.assertEqual(self.value("SELECT count(*) FROM totp_factors WHERE user_id = %s", ANA), 0)


class ChangeTests(RecoveryTestCase):
    async def test_current_session_stays_and_the_others_end(self):
        await self.protected(ANA)
        here, there = await self.enter_with_factor(ANA), await self.enter_with_factor(ANA)
        pending = await self.link(ANA)
        opened, changed = await self.change(here, self.code(ANA))
        self.assertEqual((opened.step, changed), (Step.READY, True))
        self.assertEqual(await self.steps(there, opened.token), [Step.ENDED, Step.READY])
        self.assertIn(("password.changed", "succeeded"), self.trail(ANA))
        self.assertEqual(self.notices(ANA)[-1], "password_changed")
        with self.assertRaises(ResetRefused):
            await recovery.view_reset(self.database, pending)
        with self.assertRaises(SignInRefused):
            await self.sign_in(ANA, PASSWORD)

    async def test_every_proof_is_asked_again(self):
        await self.protected(ANA)
        token = await self.enter_with_factor(ANA)
        with self.assertRaises(FactorRequired):
            await self.change(token)
        with self.assertRaises(PasswordRejected):
            await self.change(token, self.code(ANA), new=PASSWORD)
        with self.assertRaises(PasswordRejected):
            await self.change(token, self.code(ANA), new="curta")
        with self.assertRaises(SignInRefused):
            await self.change(token, self.code(ANA), old="não é a senha dela")
        self.assertIs(await self.step(token), Step.READY)
        # A senha conferiu e o código não: a sessão nova espera pelo código, e a senha é a mesma.
        with self.assertLogs("app.access", "WARNING"):
            opened, changed = await self.change(token, self.wrong(ANA))
        self.assertEqual((opened.step, changed), (Step.SECOND_FACTOR, False))
        self.assertIs(await self.sign_in(ANA, PASSWORD), Step.SECOND_FACTOR)

    async def test_who_has_no_factor_uses_only_the_password(self):
        self.query("UPDATE company_memberships SET role = 'seller' WHERE user_id = %s", FABIO)
        self.backdate_links()
        token = await self.enter(FABIO, A)
        here = await self.enter(FABIO, A)
        opened, changed = await self.change(here)
        self.assertEqual((opened.step, changed), (Step.READY, True))
        self.assertEqual(await self.steps(token, opened.token), [Step.ENDED, Step.READY])

    async def test_function_refuses_an_old_proof(self):
        """A rota sempre pede a senha. O banco não confia nisso."""
        await self.protected(ANA)
        token = await self.enter_with_factor(ANA)
        self.age(token, idle=1, total=11)
        new_hash = await passwords.hash_password(NEW_PASSWORD)
        async with self.database.transaction() as session:
            found = (
                await session.execute(
                    text("SELECT * FROM change_password(:token, :new, :hash, 30, 60, gen_random_uuid())"),
                    {"token": recovery.hash_token(token), "new": new_token()[1], "hash": new_hash},
                )
            ).one()
        self.assertEqual((found.outcome, found.message), ("stale", None))


class LimitTests(RecoveryTestCase):
    async def exhaust(self, person: uuid.UUID) -> None:
        self.refusals("user_credentials", person, 99)
        self.lose_the_wait()
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(SignInRefused):
            await sessions.open_session(self.database, SETTINGS, self.email(person), "não é a senha dela")

    async def exhaust_factor(self, person: uuid.UUID, before: int = 99) -> None:
        self.refusals("totp_factors", person, before)
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(FactorRefused):
            await self.present((await self.open_session(person)).token, self.wrong(person))
        self.lose_the_wait()

    async def test_only_owner_recovers_a_suspended_password(self):
        await self.protected(ANA)
        working = await self.enter_with_factor(ANA)
        await self.exhaust(ANA)
        self.assertTrue(self.suspended("user_credentials", ANA))
        self.assertIn(("password.suspended", "succeeded"), self.trail(ANA))
        self.assertEqual(self.notices(ANA)[-1], "password_locked")
        # A senha certa recebe a mesma resposta da errada: quem tenta adivinhar não descobre que acertou.
        with self.assertRaises(SignInRefused) as right:
            await self.sign_in(ANA, PASSWORD)
        with self.assertRaises(SignInRefused) as wrong:
            await self.sign_in(ANA, "não é a senha dela")
        self.assertEqual(str(right.exception), str(wrong.exception))
        # Quem está trabalhando continua, mas não confirma nada com a senha suspensa.
        self.assertIs(await self.step(working), Step.READY)
        self.lose_the_wait()
        with self.assertRaises(SignInRefused):
            await sessions.confirm_identity(self.database, SETTINGS, working, PASSWORD, A)
        self.lose_the_wait()
        await self.reset(await self.link(ANA), self.code(ANA))
        self.counter += 1
        self.assertFalse(self.suspended("user_credentials", ANA))
        opened = await sessions.open_session(self.database, SETTINGS, self.email(ANA), NEW_PASSWORD)
        self.assertIs((await self.present(opened.token, self.code(ANA))).step, Step.READY)

    async def test_time_does_not_give_back_a_suspended_password(self):
        await self.exhaust(ANA)
        self.query("UPDATE password_attempts SET last_attempt_at = now() - interval '30 days', blocked_until = NULL")
        self.query("UPDATE user_credentials SET suspended_at = now() - interval '30 days' WHERE user_id = %s", ANA)
        with self.assertRaises(SignInRefused):
            await self.sign_in(ANA, PASSWORD)

    async def test_account_without_a_proven_address_is_not_locked_forever(self):
        """Sem e-mail comprovado não há recuperação. A senha dela não passa da etapa do e-mail, com ou sem teto."""
        self.query("UPDATE users SET email_verified_at = NULL WHERE id = %s", ANA)
        await self.exhaust(ANA)
        self.assertFalse(self.suspended("user_credentials", ANA))
        self.assertIs(await self.sign_in(ANA, PASSWORD), Step.EMAIL)

    async def test_suspended_factor_asks_for_an_emergency_code_and_a_new_enrollment(self):
        emergency = (await self.protected(ANA)).recovery_codes
        working = await self.enter_with_factor(ANA)
        await self.exhaust_factor(ANA)
        self.assertTrue(self.suspended("totp_factors", ANA))
        self.assertFalse(self.suspended("user_credentials", ANA))
        self.assertEqual(self.notices(ANA)[-1], "factor_locked")
        self.assertIs(await self.step(working), Step.READY)
        token = (await self.open_session(ANA)).token
        with self.assertRaises(FactorRefused) as caught:
            await self.present(token, self.code(ANA))
        self.assertIn("suspenso", str(caught.exception))
        with self.assertRaises(FactorRefused):
            await self.reset(await self.link(ANA), self.code(ANA))  # nem para redefinir a senha
        opened = await self.present(token, emergency[0])
        # Sem empresa, sem pedidos, até cadastrar de novo.
        self.assertEqual((opened.step, (await self.read(opened.token)).company_id), (Step.ENROLLMENT, None))
        done = await self.enroll(ANA, opened.token)
        self.assertIs(done.opened.step, Step.READY)
        self.assertEqual(self.value("SELECT count(*) FROM totp_factors WHERE user_id = %s", ANA), 1)

    async def test_without_emergency_codes_the_password_is_what_stops(self):
        """Antes do teto, para as últimas tentativas ficarem com o link. Os outros casos estão em test_limits.py."""
        await self.protected(ANA)
        self.query("UPDATE recovery_codes SET used_at = now() WHERE user_id = %s", ANA)
        await self.exhaust_factor(ANA, before=89)
        self.assertEqual((self.suspended("user_credentials", ANA), self.suspended("totp_factors", ANA)), (True, False))
        await self.reset(await self.link(ANA), self.code(ANA))
        self.assertIs(await self.sign_in(ANA, NEW_PASSWORD), Step.SECOND_FACTOR)

    async def test_both_suspended_still_have_a_way_out(self):
        emergency = (await self.protected(ANA)).recovery_codes
        await self.exhaust_factor(ANA)
        await self.exhaust(ANA)
        await self.reset(await self.link(ANA), emergency[0])
        opened = await sessions.open_session(self.database, SETTINGS, self.email(ANA), NEW_PASSWORD)
        self.assertIs((await self.present(opened.token, emergency[1])).step, Step.ENROLLMENT)

    async def test_hundredth_refusal_at_once_suspends_once(self):
        self.refusals("user_credentials", ANA, 99)
        with self.assertLogs("app.access", "WARNING"):
            await asyncio.gather(
                *(sessions.open_session(self.database, SETTINGS, self.email(ANA), "errada demais") for _ in range(4)),
                return_exceptions=True,
            )
        self.assertEqual(self.notices(ANA).count("password_locked"), 1)

    async def test_invitation_does_not_take_a_suspended_password(self):
        self.query("UPDATE user_credentials SET suspended_at = now() WHERE user_id = %s", FABIO)
        self.query(
            "UPDATE company_memberships SET deactivated_at = now() WHERE company_id = %s AND user_id = %s", A, FABIO
        )
        issued = await self.issue(email=self.email(FABIO))
        with self.assertLogs("app.access", "WARNING"):
            state = await self.accept(issued, PASSWORD, None)
        self.assertEqual(state.value, "refused")


class LostDeviceTests(RecoveryTestCase):
    async def test_lost_device_leads_only_to_a_new_enrollment(self):
        emergency = (await self.protected(ANA)).recovery_codes
        on_the_phone = await self.enter_with_factor(ANA)
        token = (await self.open_session(ANA)).token
        with self.assertRaises(FactorRefused):  # o aparelho perdido não prova que ele foi perdido
            await present(self.database, SETTINGS, token, self.code(ANA), lost=True)
        opened = await present(self.database, SETTINGS, token, emergency[0], lost=True)
        self.assertIs(opened.step, Step.ENROLLMENT)
        self.assertIs(await self.step(on_the_phone), Step.ENDED)
        self.assertIn(("factor.suspended", "succeeded"), self.trail(ANA))
        # O aplicativo antigo já não serve, mesmo que ela pare no meio do novo cadastro.
        with self.assertRaises(FactorRefused):
            await self.present((await self.open_session(ANA)).token, self.code(ANA))
        self.assertIs((await self.enroll(ANA, opened.token)).opened.step, Step.READY)

    async def test_nobody_gets_in_with_only_one_proof(self):
        """Só o e-mail, ou só a senha, não recuperam a conta. É o limite combinado: não há atalho."""
        await self.protected(ANA)
        self.query("UPDATE recovery_codes SET used_at = now() WHERE user_id = %s", ANA)
        code = await self.link(ANA)
        with self.assertRaises(FactorRequired):
            await self.reset(code)
        self.assertIs(await self.sign_in(ANA, PASSWORD), Step.SECOND_FACTOR)


if __name__ == "__main__":
    unittest.main()
