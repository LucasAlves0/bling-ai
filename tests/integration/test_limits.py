"""O teto de cem recusas do segundo fator, em todos os caminhos, e o que a troca da senha cancela."""

import asyncio
import unittest
import uuid
from unittest.mock import patch

import psycopg
import test_interruption
import test_recovery
from access_support import ANA, FABIO, A
from invitation_support import NEW_PASSWORD, PASSWORD
from mail_support import code_for
from session_support import SETTINGS
from support import eventually

from app.access import factors, invitations, own_account, recovery, sessions
from app.access.accounts import SignInRefused
from app.access.email_proof import ProofRefused
from app.access.factors import FactorRefused
from app.access.invitations import State
from app.access.sessions import SessionIncomplete, Step
from app.config import AdminDatabase, ApiDatabase
from app.database.errors import DatabaseFailure


class LimitTestCase(test_recovery.RecoveryTestCase):
    """Ana é a única proprietária de A."""

    async def without_codes(self, person: uuid.UUID = ANA, refusals: int = 0) -> None:
        """Alguém com o fator, sem nenhum código de emergência, e com estas recusas seguidas."""
        await self.protected(person)
        self.query("UPDATE recovery_codes SET used_at = now() WHERE user_id = %s", person)
        self.refusals("totp_factors", person, refusals)

    def count(self, person: uuid.UUID = ANA) -> int:
        return self.value("SELECT consecutive_refusals FROM totp_factors WHERE user_id = %s", person)

    def closed(self, person: uuid.UUID = ANA) -> tuple[bool, bool, bool]:
        """Senha suspensa, link suspenso, aplicativo suspenso."""
        return self.query(
            "SELECT c.suspended_at IS NOT NULL, f.reset_suspended_at IS NOT NULL, f.suspended_at IS NOT NULL "
            "FROM user_credentials c JOIN totp_factors f USING (user_id) WHERE c.user_id = %s",
            person,
        )[0]

    async def miss(self, token: str, person: uuid.UUID = ANA) -> None:
        self.lose_the_wait()
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(FactorRefused):
            await self.present(token, self.wrong(person))

    async def miss_link(self, code: str, person: uuid.UUID = ANA) -> None:
        self.lose_the_wait()
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(FactorRefused):
            await self.reset(code, self.wrong(person))


class EntranceLimitTests(LimitTestCase):
    async def test_with_emergency_codes_the_app_stops_at_one_hundred(self):
        emergency = (await self.protected(ANA)).recovery_codes
        self.refusals("totp_factors", ANA, 98)
        token = (await self.open_session(ANA)).token
        await self.miss(token)
        self.assertEqual((self.count(), self.closed()), (99, (False, False, False)))
        await self.miss(token)
        self.assertEqual((self.count(), self.closed()), (100, (False, False, True)))
        self.lose_the_wait()
        with self.assertRaisesRegex(FactorRefused, "suspenso"):
            await self.present(token, self.code(ANA))
        # O caminho legítimo: um código de emergência, e só até o novo cadastro.
        self.assertIs((await self.present(token, emergency[0])).step, Step.ENROLLMENT)

    async def test_without_codes_every_open_attempt_stops_with_the_password(self):
        """Antes, uma sessão já na etapa do código continuava tentando depois do teto, sem fim."""
        await self.without_codes()
        working = await self.enter_with_factor(ANA)
        first, second = (await self.open_session(ANA)).token, (await self.open_session(ANA)).token
        self.refusals("totp_factors", ANA, 88)
        await self.miss(first)
        self.assertEqual(self.closed(), (False, False, False))
        await self.miss(first)
        self.assertEqual(self.closed(), (True, False, False))
        self.assertEqual(self.notices(ANA)[-1], "password_locked")
        self.lose_the_wait()
        for token in (first, second):
            with self.assertRaises(SessionIncomplete) as caught:
                await self.present(token, self.code(ANA))  # nem com o código certo
            self.assertIs(caught.exception.step, Step.ENDED)
        self.assertEqual(self.count(), 90)
        # Quem já tinha terminado de entrar continua trabalhando.
        self.assertIs(await self.step(working), Step.READY)

    async def test_hundred_wrong_passwords_also_end_whoever_was_halfway(self):
        await self.protected(ANA)
        working, halfway = await self.enter_with_factor(ANA), (await self.open_session(ANA)).token
        enrolling = (await self.open_session(FABIO)).token
        self.assertEqual(await self.steps(halfway, enrolling), [Step.SECOND_FACTOR, Step.ENROLLMENT])
        for person in (ANA, FABIO):
            self.refusals("user_credentials", person, 99)
            with self.assertLogs("app.access", "WARNING"), self.assertRaises(SignInRefused):
                await sessions.open_session(self.database, SETTINGS, self.email(person), "não é a senha")
        self.assertEqual(await self.steps(working, halfway, enrolling), [Step.READY, Step.ENDED, Step.ENDED])
        # Sem isto, quem tivesse a senha antiga ainda cadastraria o próprio celular.
        with self.assertRaises(SessionIncomplete):
            await factors.start(self.database, SETTINGS, enrolling, FABIO)

    async def test_the_only_owner_comes_back_with_the_link_and_the_app(self):
        await self.without_codes(refusals=89)
        await self.miss((await self.open_session(ANA)).token)
        link = await self.link(ANA)
        with self.assertRaises(recovery.FactorRequired):
            await self.reset(link)
        self.lose_the_wait()
        await self.reset(link, self.code(ANA))
        self.counter += 1
        self.assertEqual((self.count(), self.closed()), (0, (False, False, False)))
        opened = await sessions.open_session(self.database, SETTINGS, self.email(ANA), NEW_PASSWORD)
        self.assertIs((await self.present(opened.token, self.code(ANA))).step, Step.READY)

    async def test_confirming_the_identity_counts_like_entering(self):
        await self.without_codes(refusals=89)
        working = await self.enter_with_factor(ANA)
        other = await self.enter_with_factor(ANA)
        self.refusals("totp_factors", ANA, 89)
        opened = await sessions.confirm_identity(self.database, SETTINGS, working, PASSWORD, A)
        await self.miss(opened.token)
        self.assertEqual(self.closed(), (True, False, False))
        self.assertEqual(await self.steps(opened.token, other), [Step.ENDED, Step.READY])


class LinkLimitTests(LimitTestCase):
    async def test_link_stops_without_touching_the_password(self):
        """Quem lê o e-mail da pessoa tentava códigos sem fim, e ainda derrubava a senha dela."""
        await self.without_codes(refusals=89)
        link = await self.link(ANA)
        await self.miss_link(link)
        self.assertEqual(self.closed(), (False, True, False))
        self.assertEqual(self.notices(ANA)[-1], "reset_locked")
        self.assertIn(("password.reset_suspended", "succeeded"), self.trail(ANA))
        self.lose_the_wait()
        for typed in (self.code(ANA), self.wrong(ANA), ""):
            with self.subTest(typed=typed[:1]), self.assertRaisesRegex(FactorRefused, "recuperação por e-mail"):
                await self.reset(link, typed)
        with self.assertRaisesRegex(FactorRefused, "recuperação por e-mail"):  # nem com um link novo
            await self.reset(await self.link(ANA), self.code(ANA))
        self.assertEqual(self.count(), 90)
        # Entrar com a senha e o aplicativo prova que é o titular, e reabre a recuperação.
        await self.enter_with_factor(ANA)
        self.assertEqual((self.count(), self.closed()), (0, (False, False, False)))
        await self.reset(await self.link(ANA), self.code(ANA))

    async def test_both_paths_together_never_pass_one_hundred(self):
        """Quem tem a senha e o e-mail da pessoa chega ao teto. Ela fica sem saída pela aplicação, e isso é dito."""
        await self.without_codes(refusals=89)
        first, second = (await self.open_session(ANA)).token, (await self.open_session(ANA)).token
        link = await self.link(ANA)
        await self.miss_link(link)
        for _ in range(10):
            await self.miss(first)
        self.assertEqual((self.count(), self.closed()), (100, (False, True, True)))
        self.assertEqual(self.notices(ANA)[-1], "factor_locked")
        self.lose_the_wait()
        with self.assertRaisesRegex(FactorRefused, "fale com quem administra"):
            await self.present(second, self.code(ANA))
        with self.assertRaises(FactorRefused):
            await self.reset(link, self.code(ANA))

    async def test_the_two_paths_are_never_closed_together_before_the_limit(self):
        """Errar cem senhas não pede nada. Se fechasse o que restava, bastaria isso para trancar a pessoa."""
        await self.without_codes(refusals=89)
        await self.miss_link(await self.link(ANA))
        self.refusals("user_credentials", ANA, 99)
        self.lose_the_wait()
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(SignInRefused):
            await sessions.open_session(self.database, SETTINGS, self.email(ANA), "não é a senha")
        self.assertEqual((self.count(), self.closed()), (90, (True, False, False)))
        link = await self.link(ANA)
        for _ in range(10):  # reabrir não devolve as tentativas já gastas
            await self.miss_link(link)
        self.assertEqual((self.count(), self.closed()), (100, (True, False, True)))

    async def test_correct_code_that_arrives_with_the_last_refusal(self):
        """Conferido antes de o caminho fechar, e gravado depois: não vale."""
        await self.without_codes()
        link = await self.link(ANA)
        right = self.code(ANA)

        async def close_meanwhile(password: str) -> str:
            self.query("UPDATE totp_factors SET reset_suspended_at = now()")
            return "$argon2id$ficticio"

        with (
            patch.object(recovery.passwords, "hash_password", close_meanwhile),
            self.assertRaisesRegex(FactorRefused, "recuperação por e-mail"),
        ):
            await self.reset(link, right)
        self.assertEqual(self.count(), 0)
        self.assertNotIn(("password.reset", "succeeded"), self.trail(ANA))


class InvitationLimitTests(LimitTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.without_codes(FABIO)
        self.query(
            "UPDATE company_memberships SET deactivated_at = now() WHERE company_id = %s AND user_id = %s", A, FABIO
        )
        self.invited = await self.issue(email=self.email(FABIO))

    async def answer(self, code: str, password: str = PASSWORD) -> State:
        self.lose_the_wait()
        return await invitations.accept(self.database, self.invited.token, password, keys=SETTINGS.keys(), code=code)

    async def test_codes_count_together_with_the_entrance(self):
        self.refusals("totp_factors", FABIO, 88)
        halfway = (await self.open_session(FABIO)).token
        await self.miss(halfway, FABIO)
        with self.assertLogs("app.access", "WARNING"):
            self.assertIs(await self.answer(self.wrong(FABIO)), State.FACTOR_REFUSED)
        self.assertEqual((self.count(FABIO), self.closed(FABIO)), (90, (True, False, False)))
        self.assertEqual(self.notices(FABIO)[-1], "password_locked")
        self.assertIs(await self.step(halfway), Step.ENDED)
        with self.assertLogs("app.access", "WARNING"):
            self.assertIs(await self.answer(self.code(FABIO)), State.REFUSED)

    async def test_passwords_reach_the_limit_here_too(self):
        self.refusals("user_credentials", FABIO, 99)
        with self.assertLogs("app.access", "WARNING"):
            self.assertIs(await self.answer("", "não é a senha"), State.REFUSED)
        self.assertEqual(self.closed(FABIO), (True, False, False))
        self.assertEqual(self.notices(FABIO)[-1], "password_locked")

    async def test_suspended_app_does_not_spend_the_invitation(self):
        self.query("UPDATE totp_factors SET suspended_at = now()")
        with self.assertLogs("app.access", "WARNING"):
            self.assertIs(await self.answer(self.code(FABIO)), State.FACTOR_SUSPENDED)
        self.assertEqual(self.value("SELECT failed_attempts FROM invitations WHERE id = %s", self.invited.id), 0)
        self.assertEqual(self.count(FABIO), 0)

    async def test_api_cannot_go_around_the_limit(self):
        with self.assertRaises(DatabaseFailure) as caught:
            async with self.database.transaction() as session:
                await session.execute(
                    test_recovery.text(
                        "SELECT finish_acceptance('\\x00', NULL, NULL, NULL, gen_random_uuid(), NULL, NULL)"
                    )
                )
        self.assertEqual(caught.exception.sqlstate, "42501")


class ConcurrentLimitTests(LimitTestCase):
    async def together(self, tokens: list[str]) -> None:
        """Cada um em um conjunto próprio de conexões, como em processos diferentes. Todos já conferiram o código e
        esperam para gravar a recusa quando a pessoa é destravada."""
        databases = [self.open(ApiDatabase) for _ in tokens]
        waiting = (
            "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND datname = current_database()"
        )
        with self.assertLogs("app.access", "WARNING"):
            with psycopg.connect(**self.settings(AdminDatabase).connection("conferencia")) as holding:
                holding.execute("SELECT FROM users WHERE id = %s FOR UPDATE", [ANA])
                running = [
                    asyncio.create_task(self.present(token, self.wrong(ANA), database))
                    for token, database in zip(tokens, databases, strict=True)
                ]
                await eventually(lambda: self.value(waiting) == len(tokens))
            results = await asyncio.gather(*running, return_exceptions=True)
        self.assertTrue(all(isinstance(result, FactorRefused | SessionIncomplete) for result in results), results)

    async def test_from_ninety_nine_to_one_hundred(self):
        await self.protected(ANA)
        self.refusals("totp_factors", ANA, 98)
        await self.together([(await self.open_session(ANA)).token for _ in range(3)])
        self.assertTrue(self.closed()[2])
        self.assertEqual(self.notices(ANA).count("factor_locked"), 1)
        self.assertEqual(self.trail(ANA).count(("factor.suspended", "succeeded")), 1)

    async def test_two_at_once_without_codes_close_one_path_once(self):
        await self.without_codes(refusals=89)
        await self.together([(await self.open_session(ANA)).token for _ in range(2)])
        self.assertEqual((self.count(), self.closed()), (90, (True, False, False)))
        self.assertEqual(self.notices(ANA).count("password_locked"), 1)

    async def test_what_was_interrupted_is_not_a_refusal(self):
        await self.without_codes(refusals=89)
        token, link = (await self.open_session(ANA)).token, await self.link(ANA)
        for failure in (asyncio.CancelledError, DatabaseFailure):
            broken = failure() if failure is asyncio.CancelledError else failure("08006")
            for module, call in ((factors, self.present(token, "000000")), (recovery, self.reset(link, "000000"))):
                self.query("DELETE FROM password_attempts")  # as reservas que ficaram vencem sozinhas em 30 segundos
                with (
                    self.subTest(failure=failure.__name__, module=module.__name__),
                    patch.object(module, "find_counter", side_effect=broken),
                    self.assertRaises(failure),
                ):
                    await call
        self.assertEqual((self.count(), self.closed()), (89, (False, False, False)))


class ProcessLimitTests(test_interruption.RestartTests):
    """Dois processos reais da API, com a mesma conta."""

    test_application_killed_during_the_last_attempt = None

    async def test_hundredth_refusal_in_two_processes(self):
        self.query("UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s", FABIO)
        issued = await self.issue(email="fabio@demo.example")
        self.query("UPDATE user_credentials SET consecutive_refusals = 98 WHERE user_id = %s", FABIO)
        body = {"codigo": issued.token, "tipo": "conta_existente", "senha": "não é a senha dela"}
        (_, first), (_, second) = await asyncio.gather(self.serve(), self.serve())
        answers = await asyncio.gather(*(http.post("/convites/aceite", json=body) for http in (first, second)))
        self.assertEqual([answer.status_code for answer in answers], [403, 403])
        self.assertEqual(
            self.query(
                "SELECT consecutive_refusals, suspended_at IS NOT NULL FROM user_credentials WHERE user_id = %s", FABIO
            ),
            [(100, True)],
        )
        self.assertEqual(self.value("SELECT count(*) FROM outgoing_emails WHERE kind = 'password_locked'"), 1)


class PendingEmailChangeTests(LimitTestCase):
    """Quem sabia a senha antiga pode ter pedido a troca do e-mail. Trocar a senha cancela o pedido."""

    factor_required = False
    NEW = "de.outra.pessoa@demo.example"

    async def ask_change(self, token: str) -> tuple[uuid.UUID, str]:
        await own_account.request_change(self.database, SETTINGS, token, self.NEW)
        message = self.value("SELECT id FROM outgoing_emails WHERE kind = 'change_email' AND closed_at IS NULL")
        return message, await code_for(self.worker, message)

    async def refused(self, token: str, code: str) -> None:
        with self.assertRaises(ProofRefused):
            await own_account.confirm_change(self.database, SETTINGS, token, code)
        self.assertEqual(self.email(ANA), "ana@demo.example")
        self.assertIsNone(await own_account.pending_change(self.database, ANA))

    async def test_recovering_the_password_cancels_it(self):
        message, code = await self.ask_change(await self.enter(ANA))
        issued = await self.issue("convite@demo.example")
        await self.reset(await self.link(ANA))
        self.assertEqual(await code_for(self.worker, message), "")  # na fila, não sai mais
        await self.refused(
            (await sessions.open_session(self.database, SETTINGS, "ana@demo.example", NEW_PASSWORD)).token, code
        )
        # O convite que ela tinha enviado é da empresa, e continua valendo. O aviso da troca também sai.
        self.assertIs((await invitations.preview(self.database, issued.token)).state, State.PENDING)
        self.assertEqual(self.notices(ANA), ["password_changed"])
        self.assertEqual(
            self.value("SELECT count(*) FROM outgoing_emails WHERE kind = 'password_changed' AND closed_at IS NULL"), 1
        )

    async def test_changing_the_password_cancels_it(self):
        token = await self.enter(ANA)
        message, code = await self.ask_change(token)
        opened, _ = await self.change(token)
        self.assertEqual(await code_for(self.worker, message), "")
        await self.refused(opened.token, code)

    async def test_nothing_is_cancelled_when_the_password_stays(self):
        token = await self.enter(ANA)
        _, code = await self.ask_change(token)
        link = await self.link(ANA)
        with (
            patch.object(recovery, "queue_mail", side_effect=DatabaseFailure("08006")),
            self.assertRaises(DatabaseFailure),
        ):
            await self.reset(link)  # a falha vem depois de tudo gravado, e desfaz tudo
        self.assertIsNotNone(await own_account.pending_change(self.database, ANA))
        await own_account.confirm_change(self.database, SETTINGS, token, code)
        self.assertEqual(self.email(ANA), self.NEW)

    async def test_confirming_and_recovering_at_once(self):
        """Uma espera a outra. Nunca valem as duas: o link de recuperação é do endereço antigo."""
        for _ in range(4):
            token = await self.enter(ANA)
            self.forget_the_minute()
            _, code = await self.ask_change(token)
            link = await self.link(ANA)
            other = self.open(ApiDatabase)
            results = await asyncio.gather(
                own_account.confirm_change(other, SETTINGS, token, code),
                self.reset(link, password=PASSWORD + "!"),
                return_exceptions=True,
            )
            failed = [result for result in results if isinstance(result, Exception)]
            self.assertEqual(len(failed), 1, results)
            self.assertIsInstance(failed[0], ProofRefused | recovery.ResetRefused | SessionIncomplete)
            self.query("UPDATE users SET email = 'ana@demo.example', email_verified_at = now() WHERE id = %s", ANA)
            self.query("UPDATE users SET email_verified_at = now() WHERE id = %s", ANA)
            self.query("DELETE FROM user_credentials WHERE user_id = %s", ANA)
            self.give_password(ANA)

    def forget_the_minute(self) -> None:
        self.query("UPDATE outgoing_emails SET created_at = created_at - interval '2 minutes'")


if __name__ == "__main__":
    unittest.main()
