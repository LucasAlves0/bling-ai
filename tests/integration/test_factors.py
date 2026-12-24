"""Segundo fator com PostgreSQL real: quem precisa, cadastro, uso único, códigos de emergência e avisos."""

import asyncio
import unittest
import unittest.mock

from access_support import BRUNO, DAVI, ELISA, HUGO
from factor_support import FactorTestCase
from invitation_support import PASSWORD, SETTINGS
from mail_support import MemoryMailer
from session_support import ANA, FABIO, A, B
from support import eventually

from app.access import factors, invitations, sessions
from app.access.accounts import TooManyAttempts
from app.access.factor_keys import FactorUnavailable
from app.access.factors import CodeAlreadyUsed, FactorChange, FactorRefused, ProofNeeded
from app.access.invitations import State
from app.access.permissions import Role
from app.access.sessions import ReauthenticationRequired, SessionIncomplete, Step
from app.config import AccessSettings
from app.jobs.mail import deliver

WITHOUT_KEYS = AccessSettings(_env_file=None)


class ObligationTests(FactorTestCase):
    async def test_each_profile_meets_its_own_step(self):
        """Fábio é vendedor em A e gerente em B: a regra vale para a pessoa, antes de escolher a empresa."""
        self.give_password(ELISA)
        found = {person: (await self.open_session(person)).step for person in (ANA, HUGO, BRUNO, DAVI, FABIO, ELISA)}
        self.assertEqual(found.pop(ELISA), Step.READY)
        self.assertEqual(set(found.values()), {Step.ENROLLMENT})

    async def test_a_link_that_does_not_count_does_not_oblige(self):
        self.query(
            "UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s AND company_id = %s", FABIO, B
        )
        self.assertIs((await self.open_session(FABIO)).step, Step.READY)

    async def test_enrollment_leads_inside_without_a_cycle(self):
        opened = await self.open_session(ANA)
        current = await self.read(opened.token)
        self.assertEqual((current.step, current.company_id, current.role), (Step.ENROLLMENT, None, None))
        done = await self.enroll(ANA, opened.token)
        self.assertEqual((done.opened.step, len(done.recovery_codes)), (Step.READY, 10))
        self.assertEqual(await self.steps(opened.token, done.opened.token), [Step.NONE, Step.READY])
        # Na entrada seguinte, ela apresenta o que cadastrou.
        again = await self.open_session(ANA)
        self.assertIs(again.step, Step.SECOND_FACTOR)
        self.assertIs((await self.present(again.token, self.code(ANA))).step, Step.READY)

    async def test_volunteer_presents_it_in_every_entrance(self):
        self.give_password(ELISA)
        await self.protected(ELISA)
        self.assertIs((await self.open_session(ELISA)).step, Step.SECOND_FACTOR)

    async def test_promotion_elsewhere_keeps_the_session_already_open(self):
        """Elisa vende em B. Promovida em A, continua em B, e só entra em A com a senha e o fator."""
        self.give_password(ELISA)
        self.join(ELISA, A, "seller")
        self.backdate_links()
        token = await self.enter(ELISA, B)
        self.query("UPDATE company_memberships SET role = 'manager' WHERE user_id = %s AND company_id = %s", ELISA, A)
        self.assertIs(await self.step(token), Step.READY)
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(ReauthenticationRequired):
            await self.choose(token, A)
        # Confirmar a senha para continuar em B não abre A: ainda falta o fator que A exige.
        renewed = await sessions.confirm_identity(self.database, SETTINGS, token, PASSWORD, B)
        self.assertIs(renewed.step, Step.READY)
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(ReauthenticationRequired):
            await self.choose(renewed.token, A)
        self.assertEqual((await self.read(renewed.token)).company_id, B)
        into_a = await sessions.confirm_identity(self.database, SETTINGS, renewed.token, PASSWORD, A)
        self.assertIs(into_a.step, Step.ENROLLMENT)
        done = await self.enroll(ELISA, into_a.token)
        self.assertEqual((done.opened.step, (await self.read(done.opened.token)).company_id), (Step.READY, A))
        # Uma entrada nova já pede o fator, qualquer que seja a empresa.
        self.assertIs((await self.open_session(ELISA)).step, Step.SECOND_FACTOR)

    async def test_confirming_the_password_asks_for_the_factor_again(self):
        done = await self.protected(ANA)
        renewed = await sessions.confirm_identity(self.database, SETTINGS, done.opened.token, PASSWORD)
        self.assertIs(renewed.step, Step.SECOND_FACTOR)
        self.assertIs((await self.present(renewed.token, self.code(ANA))).step, Step.READY)


class PresentingTests(FactorTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.done = await self.protected(ANA)
        self.token = (await self.open_session(ANA)).token

    async def test_same_code_never_serves_twice(self):
        code = self.code(ANA)
        opened = await self.present(self.token, code)
        other = (await self.open_session(ANA)).token
        with self.assertRaises(CodeAlreadyUsed):
            await self.present(other, code)
        # Um intervalo anterior ao último aceito também não: seria um código visto por cima do ombro.
        with self.assertRaises(CodeAlreadyUsed):
            await self.present(other, self.code(ANA, -1))
        self.assertEqual(await self.steps(opened.token, other), [Step.READY, Step.SECOND_FACTOR])
        self.assertEqual(self.query("SELECT failures, cardinality(reserved_at) FROM password_attempts"), [(0, 0)])
        self.assertIs((await self.present(other, self.code(ANA, 1))).step, Step.READY)

    async def test_two_processes_at_once_accept_a_code_only_once(self):
        """Duas entradas com o mesmo código, em conexões diferentes e no mesmo instante."""
        second, code = (await self.open_session(ANA)).token, self.code(ANA)
        answers = await asyncio.gather(
            self.present(self.token, code), self.present(second, code, self.open()), return_exceptions=True
        )
        self.assertEqual(sorted(type(answer).__name__ for answer in answers), ["CodeAlreadyUsed", "OpenedSession"])

    async def test_wrong_codes_make_the_person_wait_and_never_end_the_session(self):
        waits = []
        for _ in range(4):
            with self.assertLogs("app.access", "WARNING"), self.assertRaises(FactorRefused) as caught:
                await self.present(self.token, self.wrong(ANA))
            waits.append(caught.exception.seconds)
            self.lose_the_wait()
        self.assertEqual(waits, [0, 0, 15, 30])
        self.assertEqual(self.value("SELECT consecutive_refusals FROM totp_factors"), 4)
        # A senha certa não apaga estas recusas: quem só tem a senha não ganha palpites novos.
        fresh = (await self.open_session(ANA)).token
        self.assertEqual(self.value("SELECT failures FROM password_attempts WHERE purpose = 'second_factor'"), 4)
        self.assertIs((await self.present(fresh, self.code(ANA))).step, Step.READY)
        self.assertEqual(self.value("SELECT consecutive_refusals FROM totp_factors"), 0)
        self.assertEqual(self.trail(ANA)[-1], ("factor.confirmed", "succeeded"))
        self.assertIn(("factor.confirmed", "denied"), self.trail(ANA))

    async def test_waiting_refuses_even_the_right_code(self):
        for _ in range(3):
            with self.assertLogs("app.access", "WARNING"), self.assertRaises(FactorRefused):
                await self.present(self.token, self.wrong(ANA))
        with self.assertRaises(TooManyAttempts):
            await self.present(self.token, self.code(ANA))

    async def test_hundred_refusals_reach_the_log(self):
        self.query("UPDATE totp_factors SET consecutive_refusals = 99")
        with self.assertLogs("app.access", "WARNING") as logs, self.assertRaises(FactorRefused):
            await self.present(self.token, self.wrong(ANA))
        self.assertIn("cem recusas", "".join(logs.output))

    async def test_emergency_code_serves_once_and_warns_the_owner(self):
        code = self.done.recovery_codes[3]
        self.assertIs((await self.present(self.token, code.lower())).step, Step.READY)
        self.assertEqual((await factors.factor_state(self.database, ANA)).codes_left, 9)
        self.assertEqual(self.notices(ANA), ["factor_enabled", "recovery_used"])
        other = (await self.open_session(ANA)).token
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(FactorRefused):
            await self.present(other, code)
        # O de outra pessoa também não serve.
        theirs = (await self.protected(HUGO)).recovery_codes[0]
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(FactorRefused):
            await self.present(other, theirs)

    async def test_emergency_code_at_once_in_two_sessions_opens_one(self):
        code, second = self.done.recovery_codes[0], (await self.open_session(ANA)).token
        with self.assertLogs("app.access", "WARNING"):
            answers = await asyncio.gather(
                self.present(self.token, code), self.present(second, code, self.open()), return_exceptions=True
            )
        self.assertEqual(sorted(type(answer).__name__ for answer in answers), ["FactorRefused", "OpenedSession"])

    async def test_without_the_key_nobody_enters_and_nobody_is_punished(self):
        with self.assertLogs("app.access", "ERROR"), self.assertRaises(FactorUnavailable):
            await factors.present(self.database, WITHOUT_KEYS, self.token, self.code(ANA))
        self.assertIs(await self.step(self.token), Step.SECOND_FACTOR)
        self.assertEqual(self.value("SELECT failures FROM password_attempts WHERE purpose = 'second_factor'"), 0)

    async def test_only_the_right_step_presents_it(self):
        for token in (self.done.opened.token, "x" * 43, "curto"):
            with self.assertRaises(SessionIncomplete):
                await self.present(token, self.code(ANA))
        with self.assertRaisesRegex(FactorRefused, "seis números"):
            await self.present(self.token, "12 34")
        await self.leave(self.token)
        with self.assertRaises(SessionIncomplete) as caught:
            await self.present(self.token, self.code(ANA))
        self.assertIs(caught.exception.step, Step.ENDED)

    async def test_leaving_while_the_code_is_checked_keeps_the_person_out(self):
        real = factors.find_counter

        def leave_meanwhile(*args):
            self.query("UPDATE sessions SET ended_at = now(), end_reason = 'signed_out' WHERE ended_at IS NULL")
            return real(*args)

        with (
            unittest.mock.patch.object(factors, "find_counter", leave_meanwhile),
            self.assertRaises(SessionIncomplete),
        ):
            await self.present(self.token, self.code(ANA))
        self.assertEqual(self.value("SELECT last_counter FROM totp_factors"), 1000)  # o código não foi gasto


class ChangingTests(FactorTestCase):
    async def test_pending_enrollment_protects_nothing_and_expires(self):
        token = (await self.open_session(ANA)).token
        await factors.start(self.database, SETTINGS, token, ANA)
        abandoned = self.code(ANA, pending=True)
        self.assertIs((await self.open_session(ANA)).step, Step.ENROLLMENT)
        # Começar de novo troca a chave: o código da anterior não ativa a nova.
        await factors.start(self.database, SETTINGS, token, ANA)
        if abandoned not in {self.code(ANA, shift, pending=True) for shift in (-1, 0, 1)}:
            with self.assertRaisesRegex(FactorRefused, "hora automática"):
                await factors.activate(self.database, SETTINGS, token, abandoned)
        self.query("UPDATE totp_factors SET created_at = now() - interval '31 minutes'")
        with self.assertRaisesRegex(FactorChange, "Gere outra"):
            await factors.activate(self.database, SETTINGS, token, self.code(ANA, pending=True))
        self.assertEqual(self.query("SELECT count(*), count(activated_at) FROM totp_factors"), [(1, 0)])

    async def test_enrollment_restarted_during_the_check_does_not_activate(self):
        token = (await self.open_session(ANA)).token
        await factors.start(self.database, SETTINGS, token, ANA)
        code, real = self.code(ANA, pending=True), factors.find_counter

        def restart_meanwhile(*args):
            self.query("UPDATE totp_factors SET id = uuidv7()")
            return real(*args)

        with (
            unittest.mock.patch.object(factors, "find_counter", restart_meanwhile),
            self.assertRaisesRegex(FactorChange, "Gere outra"),
        ):
            await factors.activate(self.database, SETTINGS, token, code)

    async def test_new_device_replaces_the_old_and_ends_the_other_sessions(self):
        first = await self.protected(ANA)
        elsewhere = await self.enter_with_factor(ANA)
        old_code = self.code(ANA, 1)
        second = await self.enroll(ANA, first.opened.token)
        self.assertEqual(await self.steps(elsewhere, second.opened.token), [Step.ENDED, Step.READY])
        self.assertEqual(self.reason(elsewhere), "access_changed")
        token = (await self.open_session(ANA)).token
        for useless in (old_code, first.recovery_codes[0]):
            if useless != self.code(ANA):
                with self.assertLogs("app.access", "WARNING"), self.assertRaises(FactorRefused):
                    await self.present(token, useless)
        self.assertIs((await self.present(token, second.recovery_codes[0])).step, Step.READY)
        self.assertEqual(
            [action for action, _ in self.trail(ANA) if action in ("factor.enabled", "factor.replaced")],
            ["factor.enabled", "factor.replaced"],
        )

    async def test_changing_anything_needs_a_recent_proof(self):
        self.give_password(ELISA)
        token = (await self.protected(ELISA)).opened.token
        self.age(token, total=11)
        for change in (
            factors.start(self.database, SETTINGS, token, ELISA),
            factors.renew_codes(self.database, SETTINGS, token),
            factors.remove(self.database, SETTINGS, token),
        ):
            with self.assertRaises(ProofNeeded):
                await change
        self.assertEqual((await factors.factor_state(self.database, ELISA)).codes_left, 10)

    async def test_new_codes_cancel_all_the_previous(self):
        done = await self.protected(ANA)
        await factors.confirm_saved(self.database, SETTINGS, done.opened.token)
        self.assertTrue((await factors.factor_state(self.database, ANA)).codes_saved)
        codes = await factors.renew_codes(self.database, SETTINGS, done.opened.token)
        state = await factors.factor_state(self.database, ANA)
        self.assertEqual((state.codes_left, state.codes_saved, state.enabled, state.required), (10, False, True, True))
        token = (await self.open_session(ANA)).token
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(FactorRefused):
            await self.present(token, done.recovery_codes[0])
        self.assertIs((await self.present(token, codes[0])).step, Step.READY)
        self.assertEqual(self.notices(ANA), ["factor_enabled", "codes_renewed", "recovery_used"])
        stored = self.query("SELECT code_hash FROM recovery_codes")
        self.assertFalse({code.encode() for code in codes} & {bytes(value) for (value,) in stored})

    async def test_only_who_is_not_obliged_removes_it(self):
        self.give_password(ELISA)
        done = await self.protected(ELISA)
        elsewhere = await self.enter_with_factor(ELISA)
        opened = await factors.remove(self.database, SETTINGS, done.opened.token)
        self.assertEqual(await self.steps(opened.token, elsewhere), [Step.READY, Step.ENDED])
        self.assertEqual(self.query("SELECT 1 FROM totp_factors UNION ALL SELECT 1 FROM recovery_codes"), [])
        self.assertIs((await self.open_session(ELISA)).step, Step.READY)
        self.assertEqual(self.notices(ELISA), ["factor_enabled", "factor_disabled"])
        with self.assertRaisesRegex(FactorChange, "não tem"):
            await factors.remove(self.database, SETTINGS, opened.token)
        with self.assertRaisesRegex(FactorChange, "não tem"):
            await factors.renew_codes(self.database, SETTINGS, opened.token)

    async def test_the_profile_in_any_company_keeps_it(self):
        """Fábio, na sessão em que é só vendedor, também não remove: em B, ele é gerente."""
        await self.protected(FABIO)
        token = await self.enter_with_factor(FABIO, A)
        with self.assertRaisesRegex(FactorChange, "exige"):
            await factors.remove(self.database, SETTINGS, token)
        self.assertIn(("factor.disabled", "denied"), self.trail(FABIO))
        self.assertTrue((await factors.factor_state(self.database, FABIO)).enabled)

    async def test_nothing_changes_outside_the_right_steps(self):
        await self.protected(ANA)
        token = (await self.open_session(ANA)).token  # só a senha
        for change in (
            factors.start(self.database, SETTINGS, token, ANA),
            factors.activate(self.database, SETTINGS, token, "123456"),
            factors.renew_codes(self.database, SETTINGS, token),
            factors.remove(self.database, SETTINGS, token),
            factors.confirm_saved(self.database, SETTINGS, token),
            factors.start(self.database, SETTINGS, "curto", ANA),
        ):
            with self.assertRaises(SessionIncomplete):
                await change

    async def test_failure_in_the_middle_changes_nothing(self):
        done = await self.protected(ANA)
        with (
            unittest.mock.patch.object(factors, "queue_mail", side_effect=RuntimeError("queda")),
            self.assertRaises(RuntimeError),
        ):
            await factors.renew_codes(self.database, SETTINGS, done.opened.token)
        token = (await self.open_session(ANA)).token
        self.assertIs((await self.present(token, done.recovery_codes[0])).step, Step.READY)


class StoredTests(FactorTestCase):
    async def test_database_never_has_the_secret_nor_the_codes(self):
        token = (await self.open_session(ANA)).token
        shown = await factors.start(self.database, SETTINGS, token, ANA)
        done = await factors.activate(self.database, SETTINGS, token, self.code(ANA, pending=True))
        rows = self.query("SELECT t::text FROM totp_factors t UNION ALL SELECT r::text FROM recovery_codes r")
        text = "".join(row for (row,) in rows)
        for secret in (shown.key, *done.recovery_codes, *(code.replace("-", "") for code in done.recovery_codes)):
            self.assertNotIn(secret, text)
            self.assertNotIn(secret.encode().hex(), text)

    async def test_swapping_the_rows_gives_nobody_the_factor_of_another(self):
        """Quem altera o banco copia o próprio segredo para a conta de Ana, e ele não abre."""
        await self.protected(HUGO)
        await self.protected(ANA)
        self.query(
            "UPDATE totp_factors SET secret = (SELECT secret FROM totp_factors WHERE user_id = %s) WHERE user_id = %s",
            HUGO,
            ANA,
        )
        token = (await self.open_session(ANA)).token
        with self.assertLogs("app.access", "ERROR"), self.assertRaises(FactorUnavailable):
            await self.present(token, self.code(HUGO))

    async def test_notice_tells_what_happened_without_a_link(self):
        await self.protected(ANA)
        message = self.value("SELECT id FROM outgoing_emails WHERE kind = 'factor_enabled'")
        mailer = MemoryMailer()
        result = await deliver(self.worker, mailer, SETTINGS.public_url, message, last=False)
        mail = mailer.sent[0]
        self.assertEqual((result["entrega"], mail.to, mail.link), ("enviada", self.email(ANA), ""))
        self.assertIn("Se não foi você", " ".join(mail.paragraphs))
        self.assertIsNone(self.value("SELECT token_hash FROM outgoing_emails WHERE id = %s", message))


class AcceptanceTests(FactorTestCase):
    """Davi, proprietário em B, é convidado para A. Ele já tem o segundo fator."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.protected(DAVI)
        self.invited = await self.issue(self.email(DAVI), Role.SELLER)

    async def answer(self, code: str = "", password: str = PASSWORD) -> State:
        return await invitations.accept(self.database, self.invited.token, password, keys=SETTINGS.keys(), code=code)

    async def test_factor_is_needed_and_only_then_the_link_is_born(self):
        self.assertEqual(await self.quietly(), State.FACTOR_REQUIRED)
        self.assertIsNone(self.link(DAVI))
        self.assertEqual(self.value("SELECT failed_attempts FROM invitations WHERE id = %s", self.invited.id), 0)
        self.assertEqual(await self.answer(self.code(DAVI)), State.ACCEPTED)
        self.assertEqual(self.link(DAVI)[:2], ("seller", True))
        # O código gasto aqui não serve para entrar.
        with self.assertRaises(CodeAlreadyUsed):
            await self.present((await self.open_session(DAVI)).token, self.code(DAVI))

    async def quietly(self, *args) -> State:
        with self.assertLogs("app.access", "WARNING"):
            return await self.answer(*args)

    async def test_wrong_codes_close_the_invitation_like_wrong_passwords(self):
        seen = []
        for _ in range(5):
            seen.append(await self.quietly(self.wrong(DAVI)))
            self.lose_the_wait()
        self.assertEqual(seen, [State.FACTOR_REFUSED] * 4 + [State.CANCELLED])
        self.assertEqual(self.value("SELECT consecutive_refusals FROM totp_factors WHERE user_id = %s", DAVI), 5)
        self.assertIsNone(self.link(DAVI))

    async def test_a_wrong_password_never_says_that_there_is_a_factor(self):
        self.assertEqual(await self.quietly("", "frase errada de propósito"), State.REFUSED)
        self.assertEqual(await self.quietly(self.code(DAVI), "frase errada de propósito"), State.REFUSED)

    async def test_emergency_codes_do_not_accept_invitations(self):
        self.assertEqual(await self.quietly("AAAA-BBBB-CCCC-DDDD-EEEE-FFFF"), State.FACTOR_REFUSED)
        await self.present((await self.open_session(DAVI)).token, self.code(DAVI))
        self.assertEqual(await self.quietly(self.code(DAVI)), State.FACTOR_REUSED)


class DeadlockTests(FactorTestCase):
    async def test_presenting_and_changing_the_profile_at_once_never_hang(self):
        """As duas operações travam a pessoa e a sessão. A ordem é a mesma, então uma espera a outra."""
        await self.protected(FABIO)
        for _ in range(5):
            token = (await self.open_session(FABIO)).token
            role = self.link(FABIO, B)[0]
            change = asyncio.to_thread(
                self.query,
                "UPDATE company_memberships SET role = %s WHERE user_id = %s AND company_id = %s",
                "seller" if role == "manager" else "manager",
                FABIO,
                B,
            )
            answers = await asyncio.wait_for(
                asyncio.gather(self.present(token, self.code(FABIO)), change, return_exceptions=True), 20
            )
            self.counter += 1
            # Quando a mudança chega no meio, a reserva do código só vence em 30 segundos.
            self.query("DELETE FROM password_attempts")
            self.assertIsNone(answers[1] if isinstance(answers[1], Exception) else None)
            self.assertIsInstance(answers[0], (SessionIncomplete, sessions.OpenedSession))
        await eventually(lambda: True)


if __name__ == "__main__":
    unittest.main()
