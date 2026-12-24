"""Tentativas de senha, troca da sessão do navegador e a pergunta feita pela conexão com o Bling."""

import asyncio
import unittest
import uuid
from unittest.mock import patch

import psycopg
from access_support import BRUNO, DAVI, HUGO
from invitation_support import NEW_PASSWORD, PASSWORD, WRONG, sign_in
from session_support import ANA, FABIO, SETTINGS, A, B, SessionTestCase
from support import eventually
from test_session_concurrency import DISMISS, ConcurrencyTestCase

from app.access import passwords, sessions
from app.access.accounts import SignInRefused, TooManyAttempts
from app.access.permissions import Permission
from app.access.sessions import CurrentSession, OpenedSession, SessionIncomplete, Step
from app.access.tokens import hash_token
from app.config import AdminDatabase, ApiDatabase
from app.database.errors import DatabaseFailure, DatabaseUnavailable
from app.routers.guard import still_allowed

NOBODY = "ninguem@demo.example"
ROW = (
    "SELECT failures, cardinality(reserved_at), round(extract(epoch FROM blocked_until - last_attempt_at)) "
    "FROM password_attempts WHERE purpose = %s"
)


class SignInTestCase(SessionTestCase):
    async def log_in(self, person=ANA, password: str = PASSWORD, previous: str = "") -> OpenedSession:
        email = person if isinstance(person, str) else self.email(person)
        return await sessions.open_session(self.database, SETTINGS, email, password, previous=previous)

    async def confirm(self, token: str, password: str = PASSWORD, company=None) -> OpenedSession:
        return await sessions.confirm_identity(self.database, SETTINGS, token, password, company)

    async def refuse(self, person=ANA, times: int = 1) -> list[int]:
        waits = []
        for _ in range(times):
            with self.assertLogs("app.access", "WARNING"), self.assertRaises(SignInRefused) as caught:
                await self.log_in(person, WRONG)
            waits.append(caught.exception.seconds)
        return waits

    def refusals(self, person=ANA) -> int:
        return self.value("SELECT consecutive_refusals FROM user_credentials WHERE user_id = %s", person)


class AttemptTests(SignInTestCase):
    async def test_wait_grows_only_after_proven_refusals(self):
        seen = []
        for _ in range(9):
            seen += await self.refuse()
            self.forget_the_wait()
        self.assertEqual(seen, [0, 0, 15, 30, 60, 120, 240, 480, 900])
        self.assertEqual((self.query(ROW, "sign_in")[0][:2], self.refusals()), ((9, 0), 9))
        await self.log_in()
        self.assertEqual((self.query(ROW, "sign_in"), self.refusals()), ([], 0))

    async def test_same_answer_whether_or_not_the_account_exists(self):
        """Existente, sem senha, bloqueada, desligada e inexistente: mesma frase e mesmas esperas."""
        self.query("UPDATE users SET deactivated_at = now() WHERE id = %s", BRUNO)
        for person in (ANA, BRUNO, "elisa@demo.example", NOBODY):
            with self.subTest(person=person):
                self.assertEqual(await self.refuse(person, 3), [0, 0, 15])
                with self.assertRaisesRegex(TooManyAttempts, "^Muitas tentativas"):
                    await self.log_in(person)
        # Bloqueada, nem a senha certa muda a resposta.
        self.forget_the_wait()
        with (
            self.assertLogs("app.access", "WARNING"),
            self.assertRaisesRegex(SignInRefused, "^E-mail ou senha incorretos.$") as caught,
        ):
            await self.log_in(BRUNO)
        self.assertEqual(caught.exception.seconds, 30)  # nem a espera, que denunciaria a senha certa

    async def test_refusals_of_an_existing_account_reach_the_trail(self):
        await self.refuse()
        await self.refuse(NOBODY)
        await self.log_in()
        self.assertEqual(self.trail(ANA), [("session.opened", "denied"), ("session.opened", "succeeded")])
        self.assertEqual(self.value("SELECT count(*) FROM account_events"), 2)

    async def test_interrupted_attempts_are_not_refusals(self):
        """O banco cai durante o cálculo da senha. Nada conta, e a reserva deixa de valer sozinha."""
        with patch.object(passwords, "verify_password", side_effect=DatabaseUnavailable()):
            for _ in range(3):
                with self.assertRaises(DatabaseUnavailable):
                    await self.log_in(ANA, WRONG)
        self.assertEqual((self.query(ROW, "sign_in"), self.refusals()), ([(0, 3, None)], 0))
        with self.assertRaises(TooManyAttempts) as caught:  # as três ainda poderiam estar em andamento
            await self.log_in()
        self.assertEqual(caught.exception.seconds, 2)
        self.query(
            "UPDATE password_attempts SET reserved_at = "
            "array_fill(clock_timestamp() - interval '31 seconds', ARRAY[cardinality(reserved_at)])"
        )
        self.assertEqual((await self.log_in()).step, Step.READY)

    async def test_lost_refusal_is_not_reported_as_a_wrong_password(self):
        """Sem gravar a recusa, dizer "senha incorreta" daria palpites de graça durante uma queda."""
        self.query("ALTER FUNCTION refuse_password RENAME TO fora_do_ar")
        with self.assertRaises(DatabaseFailure):
            await self.log_in(ANA, WRONG)
        self.assertEqual(self.refusals(), 0)

    async def test_simultaneous_guesses_do_not_pass_the_limit(self):
        checked, real = 0, passwords.verify_password

        async def count(stored, password):
            nonlocal checked
            checked += 1
            await asyncio.sleep(0.05)
            return await real(stored, password)

        with patch.object(passwords, "verify_password", count), self.assertLogs("app.access", "WARNING"):
            results = await asyncio.gather(*(self.log_in(ANA, WRONG) for _ in range(12)), return_exceptions=True)
        self.assertEqual(checked, 3)
        self.assertEqual({type(result) for result in results}, {SignInRefused, TooManyAttempts})
        # Depois da terceira, uma por vez: dois pedidos juntos não valem dois palpites.
        self.forget_the_wait()
        with patch.object(passwords, "verify_password", count), self.assertLogs("app.access", "WARNING"):
            await asyncio.gather(*(self.log_in(ANA, WRONG) for _ in range(4)), return_exceptions=True)
        self.assertEqual((checked, self.refusals()), (4, 4))

    async def test_confirming_has_its_own_count(self):
        """Quem erra de propósito na página de entrada não impede quem já entrou de confirmar a senha."""
        token = await self.enter(ANA)
        await self.refuse(ANA, 3)
        with self.assertRaises(TooManyAttempts):
            await self.log_in()
        for _ in range(2):
            with self.assertLogs("app.access", "WARNING"), self.assertRaisesRegex(SignInRefused, "^Senha incorreta.$"):
                await self.confirm(token, WRONG)
        self.assertEqual((self.query(ROW, "sign_in")[0][0], self.query(ROW, "reauthentication")[0][0]), (3, 2))
        self.assertEqual(self.refusals(), 5)  # a credencial é a mesma
        await self.confirm(token)
        self.assertEqual(self.value("SELECT count(*) FROM password_attempts"), 0)

    async def test_a_day_forgets_the_wait_but_not_the_credential(self):
        await self.refuse(ANA, 3)
        await self.refuse(NOBODY, 3)
        self.query("UPDATE password_attempts SET last_attempt_at = now() - interval '25 hours', blocked_until = NULL")
        self.assertEqual(await self.refuse(), [0])
        self.assertEqual(self.refusals(), 4)
        self.assertEqual(self.value("SELECT count(*) FROM password_attempts"), 1)  # a de ninguém foi apagada

    async def test_hundred_refusals_warn_and_leave_only_the_recovery(self):
        self.query("UPDATE user_credentials SET consecutive_refusals = 98 WHERE user_id = %s", ANA)
        for expected in (False, True, True):
            with self.assertLogs("app.access", "WARNING") as logs, self.assertRaises(SignInRefused):
                await self.log_in(ANA, WRONG)
            self.assertEqual("100 recusas" in "".join(logs.output), expected)
            self.assertNotIn("ana", "".join(logs.output).lower().replace("ana ", ""))
        # A senha certa também não serve mais. Redefinir pelo e-mail a devolve (test_recovery.py).
        self.forget_the_wait()
        with self.assertRaises(SignInRefused):
            await self.log_in()

    async def test_commands_use_the_same_count(self):
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(SignInRefused):
            await sign_in(self.database, self.email(ANA), WRONG)
        self.assertEqual(self.refusals(), 1)
        self.assertEqual(await sign_in(self.database, self.email(ANA), PASSWORD), ANA)
        self.assertEqual((self.refusals(), self.query(ROW, "sign_in")), (0, []))

    def test_only_known_purposes_are_counted(self):
        with self.assertRaisesRegex(psycopg.Error, "Uso desconhecido"):
            self.query("SELECT refuse_password('invitation', %s, now(), gen_random_uuid())", NOBODY)


class ReplacementTests(SignInTestCase):
    async def test_entering_again_ends_the_session_of_this_browser_only(self):
        elsewhere, here = await self.enter(ANA), await self.enter(ANA)
        opened = await self.log_in(previous=here)
        self.assertEqual(await self.steps(elsewhere, here, opened.token), [Step.READY, Step.ENDED, Step.READY])
        self.assertEqual(self.reason(here), "signed_out")
        self.assertEqual(self.trail(ANA)[-2:], [("session.closed", "succeeded"), ("session.opened", "succeeded")])

    async def test_another_person_in_the_same_browser(self):
        first = await self.enter(FABIO, A)
        opened = await self.log_in(ANA, previous=first)
        current = await self.read(opened.token)
        self.assertEqual((current.user_id, current.role), (ANA, "owner"))
        self.assertEqual(await self.step(first), Step.ENDED)
        self.assertEqual(self.trail(FABIO)[-1], ("session.closed", "succeeded"))

    async def test_refused_password_keeps_the_previous_session(self):
        token = await self.enter(ANA)
        with self.assertRaises(SignInRefused):
            await self.log_in(password=WRONG, previous=token)
        self.assertEqual(await self.step(token), Step.READY)

    async def test_nothing_changes_if_the_opening_does_not_finish(self):
        """Encerrar a antiga e abrir a nova é uma coisa só."""
        token = await self.enter(ANA)
        self.query("ALTER TABLE sessions ADD CONSTRAINT defeito CHECK (idle_minutes < 1) NOT VALID")
        with self.assertRaises(DatabaseFailure):
            await self.log_in(previous=token)
        self.query("ALTER TABLE sessions DROP CONSTRAINT defeito")
        self.assertEqual((await self.step(token), self.value("SELECT count(*) FROM sessions")), (Step.READY, 1))

    async def test_unknown_or_dead_previous_code_does_not_matter(self):
        dead = await self.enter(ANA)
        await self.leave(dead)
        for previous in ("", "curto", "c" * 43, dead):
            self.assertEqual((await self.log_in(previous=previous)).step, Step.READY)


class CleaningTests(SignInTestCase):
    async def test_cleaning_reads_only_what_expired(self):
        """Cada login apaga sessões vencidas. Sem usar o índice, ele leria todas as que ainda valem."""
        await self.enter(ANA)
        self.query(
            "INSERT INTO sessions (token_hash, user_id, created_at, expires_at, last_activity_at, "
            "password_confirmed_at, idle_minutes) SELECT sha256(n::text::bytea), user_id, opened, "
            "opened + interval '12 hours', opened, opened, idle_minutes FROM sessions, generate_series(1, 53) AS n, "
            "LATERAL (SELECT created_at - CASE WHEN n > 50 THEN interval '37 hours' ELSE interval '0' END) o (opened)"
        )
        with psycopg.connect(**self.settings(AdminDatabase).connection("conferencia")) as connection:
            connection.execute("SET LOCAL enable_seqscan = off")
            connection.execute(
                "SELECT open_session('ninguem', 'x', NULL, now(), '', NULL, false, NULL, 12, 30, 60, gen_random_uuid())"
            )
            index = "'ix_sessions_expires_at'::regclass"
            read = f"SELECT pg_stat_get_xact_numscans({index}), pg_stat_get_xact_tuples_returned({index})"  # noqa: S608
            self.assertEqual(connection.execute(read).fetchone(), (1, 3))
            self.assertEqual(connection.execute("SELECT count(*) FROM sessions").fetchone(), (51,))


class ConfirmationTests(SignInTestCase):
    async def test_new_code_new_deadline_and_the_same_company(self):
        token = await self.enter(FABIO, A)
        self.age(token, total=600, idle=5)
        before = (await self.read(token)).expires_at
        confirmed = await self.confirm(token, company=A)
        current = await self.read(confirmed.token)
        self.assertEqual((confirmed.step, current.company_id, current.role), (Step.READY, A, "seller"))
        self.assertGreater(current.expires_at, before)
        self.assertTrue(current.password_is_recent)
        self.assertEqual((await self.step(token), self.reason(token)), (Step.ENDED, "signed_out"))

    async def test_enters_the_company_that_asked_for_the_password(self):
        token = await self.enter(FABIO, A)
        self.query("UPDATE company_memberships SET role = 'admin' WHERE user_id = %s AND company_id = %s", FABIO, B)
        with self.assertRaises(sessions.ReauthenticationRequired):
            await self.choose(token, B)
        current = await self.read((await self.confirm(token, company=B)).token)
        self.assertEqual((current.company_id, current.role), (B, "admin"))

    async def test_company_out_of_reach_leaves_the_choice_to_the_person(self):
        self.query(DISMISS, FABIO, B)
        for company in (B, uuid.uuid4()):
            confirmed = await self.confirm(await self.enter(FABIO, A), company=company)
            self.assertEqual(confirmed.step, Step.COMPANY)

    async def test_only_a_living_session_can_confirm(self):
        expired, ended = await self.enter(ANA), await self.enter(ANA)
        self.age(expired, total=721)
        await self.leave(ended)
        idle = await self.enter(ANA)
        self.age(idle, idle=31)
        moved = await self.enter(FABIO)
        await self.choose(moved, A)
        cases = (expired, Step.EXPIRED), (idle, Step.EXPIRED), (ended, Step.ENDED), (moved, Step.NONE), ("x", Step.NONE)
        for token, step in cases:
            with self.assertRaises(SessionIncomplete) as caught:
                await self.confirm(token)
            self.assertIs(caught.exception.step, step)
        self.assertEqual(self.value("SELECT count(*) FROM password_attempts"), 0)  # sem gastar uma tentativa

    async def test_password_of_someone_else_does_not_serve(self):
        other = passwords.compute_hash(NEW_PASSWORD)
        self.query("UPDATE user_credentials SET password_hash = %s WHERE user_id = %s", other, DAVI)
        token = await self.enter(ANA)
        with self.assertRaises(SignInRefused):
            await self.confirm(token, NEW_PASSWORD)
        self.assertEqual(await self.step(token), Step.READY)

    async def test_signing_out_during_the_check_wins(self):
        """Sem isto, sair de todos os aparelhos deixaria nascer uma sessão nova logo depois."""
        for leaving in (self.leave, self.leave_all):
            token, real = await self.enter(ANA), passwords.verify_password

            async def leave_first(stored, password, token=token, real=real, leaving=leaving):
                await leaving(token)
                return await real(stored, password)

            checking = patch.object(passwords, "verify_password", leave_first)
            with checking, self.assertRaises(SessionIncomplete) as caught:
                await self.confirm(token)
            self.assertIs(caught.exception.step, Step.ENDED)
            self.assertEqual(self.value("SELECT count(*) FROM sessions WHERE ended_at IS NULL"), 0)

    async def test_password_changed_during_the_check(self):
        """A frase continua sendo a de quem já entrou: não há e-mail nenhum neste pedido."""
        opened, real = await self.log_in(), passwords.verify_password

        def change_after(*given):
            result = real(*given)
            self.query("UPDATE user_credentials SET password_hash = '$argon2id$outro' WHERE user_id = %s", ANA)
            return result

        with (
            patch.object(passwords, "verify_password", change_after),
            self.assertRaisesRegex(SignInRefused, "^Senha incorreta.$"),
        ):
            await self.confirm(opened.token)

    async def test_company_changed_in_another_tab_during_the_check(self):
        token, moved, real = await self.enter(FABIO, A), [], passwords.verify_password

        async def move_first(stored, password):
            moved.append((await self.choose(token, B)).token)
            return await real(stored, password)

        with patch.object(passwords, "verify_password", move_first):
            confirmed = await self.confirm(token, company=A)
        self.assertEqual((await self.read(confirmed.token)).company_id, A)
        self.assertEqual(await self.step(moved[0]), Step.ENDED)


class OwnerTests(SignInTestCase):
    """O retorno do Bling não traz o cookie. A tentativa pergunta pela sessão que a começou."""

    async def owner(self, person=ANA, company=A) -> tuple[str, CurrentSession]:
        token = await self.enter(person, company)
        return token, await self.read(token)

    async def still(self, current: CurrentSession, database=None) -> bool:
        settings = SETTINGS.model_copy(update={"bling_company": A})
        return await still_allowed(database or self.database, settings, current, Permission.MANAGE_BLING)

    async def test_only_the_same_person_in_the_same_company(self):
        _, ana = await self.owner()
        self.assertTrue(await self.still(ana))
        self.assertTrue(await self.still(ana, self.open(ApiDatabase)))  # como em outro processo da API
        _, davi = await self.owner(DAVI, B)
        for wrong in (
            CurrentSession(Step.READY, davi.session_id, ana.user_id, A),
            CurrentSession(Step.READY, ana.session_id, davi.user_id, A),
            CurrentSession(Step.READY, ana.session_id, ana.user_id, B),
            CurrentSession(Step.READY, uuid.uuid4(), ana.user_id, A),
            CurrentSession(Step.READY),
        ):
            self.assertIs(await self.still(wrong), False)
        self.assertTrue(await self.still((await self.owner(HUGO))[1]))  # um administrador também conecta
        self.assertIs(await self.still(davi), False)  # proprietário, mas de uma empresa sem o Bling
        for person in (FABIO, BRUNO):
            self.assertIs(await self.still((await self.owner(person, A))[1]), False)

    async def test_every_way_of_losing_access_counts(self):
        self.query("INSERT INTO company_memberships (company_id, user_id, role) VALUES (%s, %s, 'owner')", A, DAVI)
        member = "UPDATE company_memberships SET {} WHERE user_id = %s AND company_id = %s"
        cases = {
            "saiu": lambda token: self.leave(token),
            "saiu de todas": lambda token: self.leave_all(token),
            "venceu": lambda token: self.age(token, total=721),
            "parou": lambda token: self.age(token, idle=31),
            "perfil": lambda _: self.query(member.format("role = 'admin'"), ANA, A),
            "desligamento": lambda _: self.query(member.format("deactivated_at = now()"), ANA, A),
            "bloqueio": lambda _: self.query("UPDATE users SET deactivated_at = now() WHERE id = %s", ANA),
            "empresa": lambda _: self.query("UPDATE companies SET deactivated_at = now() WHERE id = %s", A),
        }
        for name, change in cases.items():
            token, current = await self.owner()
            self.assertTrue(await self.still(current), name)
            if (result := change(token)) is not None and asyncio.iscoroutine(result):
                await result
            with self.subTest(change=name):
                self.assertIs(await self.still(current), False)
            self.query(member.format("role = 'owner', deactivated_at = NULL"), ANA, A)
            self.query("UPDATE users SET deactivated_at = NULL WHERE id = %s", ANA)
            self.query("UPDATE companies SET deactivated_at = NULL WHERE id = %s", A)
            self.backdate_links()

    async def test_asking_is_not_activity(self):
        token, current = await self.owner()
        self.age(token, idle=20)
        self.assertTrue(await self.still(current))
        self.assertGreater(
            self.value("SELECT extract(epoch FROM clock_timestamp() - last_activity_at) FROM sessions"), 1000
        )


class LockTests(ConcurrencyTestCase):
    async def test_entering_and_signing_out_everywhere_do_not_lock_each_other(self):
        """Uma troca de sessão e a saída geral da dona da sessão anterior, ao mesmo tempo."""
        first = await self.enter(FABIO, A)
        self.other.execute("SELECT FROM users WHERE id = %s FOR NO KEY UPDATE", (FABIO,))
        opening = asyncio.create_task(
            sessions.open_session(self.database, SETTINGS, self.email(ANA), PASSWORD, previous=first)
        )
        # A abertura encerra a sessão de Fábio sem esperar por quem está com o cadastro dele.
        opened = await asyncio.wait_for(opening, 10)
        self.other.execute("SELECT * FROM close_all_sessions(%s, 30, 60, gen_random_uuid())", (hash_token(first),))
        self.other.commit()
        self.assertEqual(await self.steps(first, opened.token), [Step.ENDED, Step.READY])

    async def test_cleaning_up_waits_for_nobody(self):
        """Uma linha vencida em uso por outra entrada é deixada para depois."""
        self.query(
            "INSERT INTO password_attempts VALUES ('sign_in', sha256(convert_to(%s, 'UTF8')), 5, "
            "now() - interval '25 hours')",
            NOBODY,
        )
        self.other.execute("SELECT FROM password_attempts FOR UPDATE")
        await asyncio.wait_for(self.enter(ANA), 5)
        self.other.commit()
        self.assertEqual(self.value("SELECT count(*) FROM password_attempts"), 1)

    async def test_two_first_attempts_of_the_day_do_not_lock_each_other(self):
        """Cada uma encontra a linha vencida da outra para apagar. Ninguém pode esperar em círculo."""
        await self.enter(ANA)
        for email in (self.email(ANA), self.email(BRUNO)):
            self.query(
                "INSERT INTO password_attempts VALUES ('sign_in', sha256(convert_to(%s, 'UTF8')), 5, "
                "now() - interval '25 hours')",
                email,
            )
        begin = "SELECT wait_seconds FROM begin_sign_in(%s)"
        self.assertEqual(self.other.execute(begin, (self.email(ANA),)).fetchone(), (0,))
        # A primeira apagou a linha da segunda e ainda não terminou: a segunda espera e segue.
        waiting = self.in_background(begin, self.email(BRUNO))
        await self.waiting(waiting)
        self.other.commit()
        self.assertEqual(await waiting, [(0,)])
        await eventually(lambda: self.value("SELECT count(*) FROM password_attempts") == 2)


if __name__ == "__main__":
    unittest.main()
