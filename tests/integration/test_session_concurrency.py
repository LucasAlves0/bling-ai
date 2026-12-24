"""Operações simultâneas sobre as sessões, com a ordem escolhida pelo teste.

Uma conexão segura a transação aberta, a outra espera uma trava de verdade, e só então a primeira
confirma. Sem isso, as duas poderiam só ter acontecido uma depois da outra.
"""

import asyncio
import subprocess
import sys
import unittest
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import psycopg
from access_support import BRUNO
from invitation_support import PASSWORD
from session_support import ANA, FABIO, SETTINGS, A, B, SessionTestCase
from support import ProcessTestCase, eventually

from app.access import passwords, sessions
from app.access.accounts import SignInRefused
from app.access.context import company_transaction
from app.access.sessions import CodeReplaced, ReauthenticationRequired, SessionIncomplete, SignOut, Step
from app.access.tokens import hash_token, new_token
from app.config import AdminDatabase, ApiDatabase
from app.database.errors import DatabaseFailure

CHOOSE = "SELECT choose_company(%s, %s, %s, 30, 60, gen_random_uuid())"
OPEN = "SELECT open_session(%s, %s, NULL, clock_timestamp(), %s, NULL, false, NULL, 12, 30, 60, gen_random_uuid())"
READ = "SELECT step FROM read_session(%s, true, 30, 60)"
LINK = "UPDATE company_memberships SET {} WHERE user_id = %s AND company_id = %s"
DISMISS, PROMOTE = LINK.format("deactivated_at = now()"), LINK.format("role = 'admin'")
BLOCK = "UPDATE users SET deactivated_at = now() WHERE id = %s"
PERSON_LOCKED = "SELECT FROM users WHERE id = %s FOR NO KEY UPDATE", (FABIO,)
# O prazo vence durante a espera: o relógio não é adiantado, o prazo é que recua.
DEADLINE = "UPDATE sessions SET expires_at = last_activity_at + interval '1 second' WHERE token_hash = %s"


class ConcurrencyTestCase(SessionTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.other = psycopg.connect(**self.settings(AdminDatabase).connection("concorrente"))
        self.addCleanup(self.other.close)

    async def waiting(self, task: asyncio.Task, people: int = 1) -> None:
        """Só segue quando a outra operação estiver mesmo parada em uma trava."""
        blocked = "SELECT count(*) FROM pg_stat_activity WHERE datname = %s AND wait_event_type = 'Lock'"
        await eventually(lambda: task.done() or self.value(blocked, self.name) == people)
        self.assertFalse(task.done(), "a operação não esperou")

    async def after(self, operation, *statements):
        """Executa `operation` enquanto a outra transação está aberta e a confirma em seguida."""
        for statement, parameters in statements:
            self.other.execute(statement, parameters)
        task = asyncio.create_task(operation)
        await self.waiting(task)
        self.other.commit()
        return await task

    def in_background(self, statement: str, *parameters) -> asyncio.Task:
        return asyncio.create_task(asyncio.to_thread(self.query, statement, *parameters))


class ChoosingTests(ConcurrencyTestCase):
    async def test_dismissed_while_choosing_the_company(self):
        token = await self.enter(FABIO)
        with self.assertRaises(SessionIncomplete) as caught:
            await self.after(self.choose(token, A), (DISMISS, (FABIO, A)))
        self.assertIs(caught.exception.step, Step.ENDED)
        self.assertEqual(self.reason(token), "access_changed")

    async def test_dismissed_right_after_choosing(self):
        """A escolha ganha a corrida: o desligamento espera e encerra a sessão que acabou de entrar."""
        token, replacement = await self.enter(FABIO), new_token()
        self.other.execute(CHOOSE, (hash_token(token), replacement[1], A))
        dismissal = self.in_background(DISMISS, FABIO, A)
        await self.waiting(dismissal)
        self.other.commit()
        await dismissal
        self.assertEqual(await self.step(replacement[0]), Step.ENDED)

    async def test_company_deactivated_while_choosing(self):
        token = await self.enter(FABIO)
        closing = ("UPDATE companies SET deactivated_at = now() WHERE id = %s", (A,))
        self.assertIsNone(await self.after(self.choose(token, A), closing))
        self.assertEqual(await self.step(token), Step.COMPANY)

    async def test_blocked_while_choosing(self):
        token = await self.enter(FABIO)
        with self.assertRaises(SessionIncomplete):
            await self.after(self.choose(token, B), (BLOCK, (FABIO,)))

    async def test_two_changes_of_code_have_one_winner(self):
        """A segunda não pode trocar de novo a sessão que a primeira acabou de receber."""
        token, winner = await self.enter(FABIO), new_token()
        with self.assertRaises(SessionIncomplete) as caught:
            await self.after(self.choose(token, B), (CHOOSE, (hash_token(token), winner[1], A)))
        self.assertIs(caught.exception.step, Step.NONE)
        current = await self.read(winner[0])
        self.assertEqual((current.step, current.company_id), (Step.READY, A))

    async def test_person_leaves_while_choosing(self):
        token = await self.enter(FABIO)
        leaving = ("SELECT close_session(%s, 30, 60, gen_random_uuid())", (hash_token(token),))
        with self.assertRaises(SessionIncomplete) as caught:
            await self.after(self.choose(token, A), leaving)
        self.assertIs(caught.exception.step, Step.ENDED)

    async def test_all_closed_while_the_code_changes(self):
        """O código novo não escapa: o encerramento geral procura pela pessoa, e não pelo código."""
        token, other, replacement = await self.enter(FABIO), await self.enter(FABIO, B), new_token()
        self.other.execute(CHOOSE, (hash_token(token), replacement[1], A))
        ending = asyncio.create_task(self.leave_all(other))
        await self.waiting(ending)
        self.other.commit()
        self.assertEqual(await ending, 2)
        self.assertEqual(await self.steps(replacement[0], other), [Step.ENDED, Step.ENDED])

    async def test_code_changed_after_all_were_closed(self):
        token = await self.enter(FABIO)
        closing = ("SELECT close_all_sessions(%s, 30, 60, gen_random_uuid())", (hash_token(token),))
        with self.assertRaises(SessionIncomplete) as caught:
            await self.after(self.choose(token, A), closing)
        self.assertIs(caught.exception.step, Step.ENDED)

    async def test_promoted_while_an_older_session_chooses(self):
        """A escolha espera a promoção terminar e só então compara as datas."""
        token = await self.enter(FABIO, B)
        with self.assertRaises(ReauthenticationRequired):
            await self.after(self.choose(token, A), (PROMOTE, (FABIO, A)))
        self.assertEqual((await self.read(token)).company_id, B)

    async def test_promotion_that_was_undone_does_not_stop_the_choice(self):
        token = await self.enter(FABIO, B)
        self.other.execute(PROMOTE, (FABIO, A))
        choosing = asyncio.create_task(self.choose(token, A))
        await self.waiting(choosing)
        self.other.rollback()
        self.assertEqual((await choosing).step, Step.READY)

    async def test_change_is_dated_after_it_waited(self):
        """Com now(), valeria o começo da transação, e a sessão aberta durante a espera entraria em A."""
        link = "SELECT FROM company_memberships WHERE user_id = %s AND company_id = %s FOR SHARE"
        self.other.execute(link, (FABIO, A))
        promotion = self.in_background(PROMOTE, FABIO, A)
        await self.waiting(promotion)
        during = await self.enter(FABIO, B)
        self.other.commit()
        await promotion
        with self.assertRaises(ReauthenticationRequired):
            await self.choose(during, A)

    async def test_deadline_that_passes_while_choosing(self):
        token = await self.enter(FABIO)
        self.age(token, idle=5, total=100)
        with self.assertRaises(SessionIncomplete) as caught:
            await self.after(self.choose(token, A), PERSON_LOCKED, (DEADLINE, (hash_token(token),)))
        self.assertIs(caught.exception.step, Step.EXPIRED)


class LeavingTests(ConcurrencyTestCase):
    """Duas abas usam a mesma sessão: uma troca de empresa, e a outra sai com o código anterior."""

    CLOSED = ("session.closed", "succeeded")

    async def test_leaving_while_the_code_changes(self):
        token, replacement = await self.enter(FABIO), new_token()
        change = (CHOOSE, (hash_token(token), replacement[1], A))
        self.assertEqual(await self.after(self.leave(token), change), SignOut.CLOSED)
        self.assertEqual((await self.step(replacement[0]), self.reason(replacement[0])), (Step.ENDED, "signed_out"))
        self.assertEqual(self.trail(FABIO)[-2:], [("session.company_chosen", "succeeded"), self.CLOSED])

    async def test_leaving_right_after_one_or_more_changes(self):
        """A saída partiu antes de a aba receber o código novo, e chegou depois das trocas."""
        for companies in ((A,), (A, B), (A, B, A, B)):
            first = token = await self.enter(FABIO)
            for company in companies:
                token = (await self.choose(token, company)).token
            with self.subTest(changes=len(companies)):
                self.assertEqual(await self.leave(first), SignOut.CLOSED)
                self.assertEqual(await self.step(token), Step.ENDED)
                self.assertEqual((await self.leave(first), await self.leave(token)), (SignOut.ENDED, SignOut.ENDED))
        self.assertEqual(self.trail(FABIO).count(self.CLOSED), 3)  # repetir não gera outro registro

    async def test_old_code_only_leaves(self):
        token = await self.enter(FABIO)
        chosen = await self.choose(token, A)
        before = self.row(chosen.token, "*")
        self.assertEqual((await self.read(token)).step, Step.NONE)
        with self.assertRaises(SessionIncomplete) as caught:
            await self.choose(token, B)
        self.assertIs(caught.exception.step, Step.NONE)
        self.assertEqual(self.row(chosen.token, "*"), before)

    async def test_old_code_stops_working_after_two_minutes(self):
        token = await self.enter(FABIO)
        chosen = await self.choose(token, A)
        self.retire(chosen.token, 120)
        self.assertEqual(await self.leave(token), SignOut.NONE)
        with self.assertRaises(SessionIncomplete) as caught:
            await self.leave_all(token)
        self.assertIs(caught.exception.step, Step.NONE)
        self.assertEqual(await self.step(chosen.token), Step.READY)

    async def test_each_old_code_has_its_own_two_minutes(self):
        """Uma troca nova não prolonga as anteriores: aqui, 50 segundos separam cada uma da seguinte."""
        codes = [await self.enter(FABIO)]
        for company in (A, B, A, B):
            if len(codes) > 1:
                self.retire(codes[-1], 50)
            codes.append((await self.choose(codes[-1], company)).token)
        # Trocados há 150, 100, 50 e 0 segundos: o primeiro já venceu e nem fica guardado.
        kept = [hash_token(code) for code in codes[1:-1]]
        self.assertEqual(self.row(codes[-1], "retired_token_hashes, cardinality(retired_at)"), (kept, 3))
        self.assertEqual(await self.leave(codes[0]), SignOut.NONE)
        self.retire(codes[-1], 20)
        self.assertEqual(await self.leave(codes[1]), SignOut.NONE)  # 120 segundos, sem nenhuma troca nova
        self.assertEqual(await self.step(codes[-1]), Step.READY)
        self.assertEqual(await self.leave(codes[2]), SignOut.CLOSED)

    async def test_only_the_last_codes_are_kept(self):
        codes = [await self.enter(FABIO)]
        for company in (A, B, A, B, A, B):
            codes.append((await self.choose(codes[-1], company)).token)
        kept = [hash_token(code) for code in codes[1:-1]]
        self.assertEqual(self.row(codes[-1], "retired_token_hashes")[0], kept)
        self.assertEqual((await self.leave(codes[0]), await self.leave(codes[1])), (SignOut.NONE, SignOut.CLOSED))

    async def test_leaving_touches_no_independent_session(self):
        """Nem as abertas antes, nem um login feito depois da saída."""
        other, token = await self.enter(FABIO, B), await self.enter(FABIO)
        await self.choose(token, A)
        self.assertEqual(await self.leave(token), SignOut.CLOSED)
        later = await self.enter(FABIO, B)
        self.assertEqual(await self.leave(token), SignOut.ENDED)
        self.assertEqual(await self.steps(other, later), [Step.READY, Step.READY])

    async def test_leaving_everywhere_while_the_same_code_changes(self):
        other, token, replacement = await self.enter(FABIO, B), await self.enter(FABIO), new_token()
        change = (CHOOSE, (hash_token(token), replacement[1], A))
        self.assertEqual(await self.after(self.leave_all(token), change), 2)
        self.assertEqual(await self.steps(replacement[0], other), [Step.ENDED, Step.ENDED])

    async def test_leaving_everywhere_needs_the_current_code(self):
        """Um código já trocado não começa uma saída geral, e a resposta não parece um sucesso."""
        other, old = await self.enter(FABIO, B), await self.enter(FABIO)
        current = (await self.choose(old, A)).token
        before = self.trail(FABIO)
        with self.assertRaises(CodeReplaced):
            await self.leave_all(old)
        self.assertEqual((await self.steps(other, current), self.trail(FABIO)), ([Step.READY] * 2, before))
        self.assertEqual(await self.leave_all(current), 2)  # o mesmo pedido, com o código novo
        with self.assertRaises(SessionIncomplete) as caught:
            await self.leave_all(old)
        self.assertIs(caught.exception.step, Step.ENDED)  # não há mais o que repetir

    async def test_two_tabs_leave_at_the_same_time(self):
        token = await self.enter(FABIO, A)
        first = ("SELECT close_session(%s, 30, 60, gen_random_uuid())", (hash_token(token),))
        self.assertEqual(await self.after(self.leave(token), first), SignOut.ENDED)
        self.assertEqual(self.trail(FABIO).count(self.CLOSED), 1)

    async def test_revoked_while_leaving(self):
        token = await self.enter(FABIO, A)
        self.assertEqual(await self.after(self.leave(token), (PROMOTE, (FABIO, A))), SignOut.ENDED)
        self.assertEqual(self.reason(token), "access_changed")
        self.assertNotIn(self.CLOSED, self.trail(FABIO))


class OpeningTests(ConcurrencyTestCase):
    def opening(self, person=ANA):
        return sessions.open_session(self.database, SETTINGS, self.email(person), PASSWORD)

    async def test_simultaneous_sessions_are_independent(self):
        database = self.open(ApiDatabase, pool_size=5)
        # Um por vez no cálculo da senha, e todos juntos no banco.
        confirmed = [await sessions.confirm_password(database, self.email(ANA), PASSWORD) for _ in range(2)]
        with patch_confirmation(confirmed):
            opened = await asyncio.gather(*(self.opening() for _ in range(2)))
        self.assertEqual(len({session.token for session in opened}), 2)
        await self.leave(opened[0].token)
        self.assertEqual(await self.steps(*(session.token for session in opened)), [Step.ENDED, Step.READY])

    async def test_changes_during_the_opening(self):
        new_hash = passwords.compute_hash("uma frase fictícia diferente")
        for name, statement, parameters in (
            ("conta bloqueada", BLOCK, (FABIO,)),
            ("senha trocada", "UPDATE user_credentials SET password_hash = %s WHERE user_id = %s", (new_hash, FABIO)),
        ):
            # Quem troca a senha trava a pessoa antes, como a entrega 4.2.5 deverá fazer.
            lock = ("SELECT FROM users WHERE id = %s FOR NO KEY UPDATE", (FABIO,))
            with self.subTest(name=name), self.assertRaises(SignInRefused):
                await self.after(self.opening(FABIO), lock, (statement, parameters))
            self.query("UPDATE users SET deactivated_at = NULL")
            self.assertEqual(self.value("SELECT count(*) FROM sessions WHERE ended_at IS NULL"), 0)

    async def test_dismissed_during_the_opening(self):
        """Fábio perde A enquanto entra: sobra B, que já é escolhida."""
        opened = await self.after(self.opening(FABIO), (DISMISS, (FABIO, A)))
        self.assertEqual((opened.step, (await self.read(opened.token)).company_id), (Step.READY, B))

    async def test_access_that_changes_while_the_password_is_checked(self):
        """A sessão é gravada depois da mudança, mas a senha é de antes dela."""
        for person, step in ((FABIO, Step.COMPANY), (BRUNO, Step.COMPANY)):
            confirmed = await sessions.confirm_password(self.database, self.email(person), PASSWORD)
            self.query(LINK.format("role = 'admin'"), person, A)
            with patch_confirmation([confirmed]):
                opened = await self.opening(person)
            with self.subTest(person=person):
                self.assertEqual(opened.step, step)  # nem a única empresa de Bruno é escolhida sozinha
                with self.assertRaises(ReauthenticationRequired):
                    await self.choose(opened.token, A)
        self.assertEqual((await self.opening(BRUNO)).step, Step.READY)

    async def test_password_typed_after_the_change_and_before_its_confirmation(self):
        """A mudança vale desde que a linha foi alterada, e não desde o fim da transação dela."""
        opened = await self.after(self.opening(FABIO), (PROMOTE, (FABIO, A)))
        identity = (await self.read((await self.choose(opened.token, A)).token)).identity()
        async with company_transaction(self.database, identity) as operation:
            self.assertEqual(operation.access.role, "admin")

    async def test_time_of_the_password_cannot_be_in_the_future(self):
        """Uma hora adiantada faria uma senha velha parecer mais nova que a mudança."""
        confirmed = await sessions.confirm_password(self.database, self.email(ANA), PASSWORD)
        late = replace(confirmed, started_at=confirmed.started_at + timedelta(minutes=1))
        with patch_confirmation([late]), self.assertRaises(DatabaseFailure):
            await self.opening(ANA)
        self.assertEqual(self.value("SELECT count(*) FROM sessions"), 0)

    async def test_changed_right_after_the_opening(self):
        stored = self.value("SELECT password_hash FROM user_credentials WHERE user_id = %s", ANA)
        self.query("UPDATE company_memberships SET role = 'owner' WHERE user_id = %s AND company_id = %s", FABIO, A)
        for statement, parameters in ((LINK.format("role = 'admin'"), (ANA, A)), (BLOCK, (ANA,))):
            token, token_hash = new_token()
            self.other.execute(OPEN, (self.email(ANA), stored, token_hash))
            change = self.in_background(statement, *parameters)
            await self.waiting(change)
            self.other.commit()
            await change
            self.assertEqual(await self.step(token), Step.ENDED)

    async def test_login_in_progress_is_also_closed_with_all(self):
        stored = self.value("SELECT password_hash FROM user_credentials WHERE user_id = %s", ANA)
        current, (token, token_hash) = await self.enter(ANA), new_token()
        self.other.execute(OPEN, (self.email(ANA), stored, token_hash))
        ending = asyncio.create_task(self.leave_all(current))
        await self.waiting(ending)
        self.other.commit()
        self.assertEqual(await ending, 2)
        self.assertEqual(await self.step(token), Step.ENDED)

    async def test_login_that_waited_for_leaving_everywhere_stays_open(self):
        """Começou antes de a saída terminar, mas só entrou depois dela."""
        closing = ("SELECT close_all_sessions(%s, 30, 60, gen_random_uuid())", (hash_token(await self.enter(FABIO)),))
        opened = await self.after(self.opening(FABIO), closing)
        self.assertEqual(await self.step(opened.token), Step.COMPANY)


class ReadingTests(ConcurrencyTestCase):
    async def test_deadline_that_passes_while_waiting(self):
        """O prazo é conferido de novo depois da espera, e não só antes."""
        token = await self.enter(ANA)
        self.age(token, idle=5, total=100)
        current = await self.after(self.read(token), (DEADLINE, (hash_token(token),)))
        self.assertEqual((current.step, current.user_id), (Step.EXPIRED, None))

    async def test_activity_already_written_is_not_written_again(self):
        """Duas requisições leram o uso antigo. Só a primeira grava, mesmo que a outra já esteja esperando."""
        token = await self.enter(ANA)
        self.age(token, idle=5)
        first = "UPDATE sessions SET last_activity_at = clock_timestamp() - interval '10 seconds' WHERE token_hash = %s"
        self.other.execute(first, (hash_token(token),))
        written = self.other.execute("SELECT last_activity_at FROM sessions").fetchone()
        self.assertEqual((await self.after(self.read(token))).step, Step.READY)
        self.assertEqual(self.row(token, "last_activity_at"), written)

    async def test_activity_that_arrived_first_wins_over_the_inactivity(self):
        """A outra requisição gravou o uso; esta, que leu antes, não pode encerrar por inatividade."""
        token = await self.enter(ANA)
        self.age(token, idle=31)
        used = "UPDATE sessions SET last_activity_at = clock_timestamp() WHERE token_hash = %s"
        current = await self.after(self.read(token), (used, (hash_token(token),)))
        self.assertEqual((current.step, self.reason(token)), (Step.READY, None))

    async def test_inactivity_that_arrived_first_is_final(self):
        token = await self.enter(ANA)
        self.age(token, idle=5)
        ended = "UPDATE sessions SET ended_at = clock_timestamp(), end_reason = 'idle' WHERE token_hash = %s"
        self.assertEqual((await self.after(self.read(token), (ended, (hash_token(token),)))).step, Step.EXPIRED)

    async def test_revoked_while_the_activity_is_written(self):
        token = await self.enter(FABIO, A)
        self.age(token, idle=5)
        self.assertEqual((await self.after(self.read(token), (PROMOTE, (FABIO, A)))).step, Step.ENDED)

    async def test_code_changed_while_the_activity_is_written(self):
        token = await self.enter(FABIO, A)
        self.age(token, idle=5)
        change = (CHOOSE, (hash_token(token), new_token()[1], B))
        self.assertEqual((await self.after(self.read(token), change)).step, Step.NONE)

    async def test_simultaneous_activity_is_written_without_errors(self):
        token = await self.enter(ANA)
        self.age(token, idle=5)
        found = await asyncio.gather(*(self.read(token) for _ in range(5)))
        self.assertEqual({current.step for current in found}, {Step.READY})

    async def test_reading_does_not_wait_for_a_change_in_progress(self):
        """Sem o que gravar, conferir uma sessão não para em nenhuma trava."""
        token = await self.enter(FABIO, A)
        self.other.execute(PROMOTE, (FABIO, A))
        async with asyncio.timeout(5):
            self.assertEqual((await self.read(token)).step, Step.READY)  # a mudança ainda não foi confirmada
        self.other.commit()
        self.assertEqual((await self.read(token)).step, Step.ENDED)


class LockOrderTests(ConcurrencyTestCase):
    async def test_crossed_operations_do_not_lock_each_other(self):
        """Muitas mudanças cruzadas sobre as mesmas pessoas. Um impasse viraria um erro 40P01."""
        database = self.open(ApiDatabase, pool_size=5)
        for _ in range(3):
            tokens = [await self.enter(FABIO, company, database) for company in (A, B, A)]
            results = await asyncio.gather(
                self.in_background(PROMOTE, FABIO, A),
                self.in_background("UPDATE companies SET deactivated_at = now() WHERE id = %s", A),
                self.choose(tokens[0], B, database),
                self.choose(tokens[1], A, database),
                self.leave_all(tokens[2], database),
                return_exceptions=True,
            )
            # Recusas possíveis, conforme quem chega primeiro: a sessão acabou, ou o acesso acabou de mudar.
            refusals = (SessionIncomplete, ReauthenticationRequired)
            unexpected = [r for r in results if isinstance(r, Exception) and not isinstance(r, refusals)]
            self.assertEqual(unexpected, [])
            self.query("UPDATE companies SET deactivated_at = NULL")
            self.query(LINK.format("role = 'seller'"), FABIO, A)

    async def test_cleaning_old_sessions_does_not_hold_them_while_waiting(self):
        """O login limpa sessões vencidas, inclusive as da própria pessoa que está sendo bloqueada."""
        self.age(await self.enter(FABIO), total=37 * 60)
        lock = ("SELECT FROM users WHERE id = %s FOR NO KEY UPDATE", (FABIO,))
        self.other.execute(*lock)
        opening = asyncio.create_task(sessions.open_session(self.database, SETTINGS, self.email(FABIO), PASSWORD))
        await self.waiting(opening)
        self.other.execute(BLOCK, (FABIO,))  # encerra as sessões dele, e nenhuma pode estar presa pelo login
        self.other.commit()
        with self.assertRaises(SignInRefused):
            await opening

    async def test_company_is_locked_before_the_sessions(self):
        """Rebaixar um proprietário e desativar a empresa: os dois querem a empresa e a sessão dele."""
        self.query("UPDATE company_memberships SET role = 'owner' WHERE user_id = %s AND company_id = %s", FABIO, A)
        await self.enter(ANA)
        closing = ("UPDATE companies SET deactivated_at = now() WHERE id = %s", (A,))
        await self.after(asyncio.to_thread(self.query, PROMOTE, ANA, A), closing)
        order = self.query(
            "SELECT tgname FROM pg_trigger WHERE tgrelid = 'company_memberships'::regclass AND NOT tgisinternal "
            "AND tgname LIKE ANY(%s) ORDER BY tgname",
            ["keep_an_owner%", "revoke%"],
        )
        self.assertEqual(order[-1], ("revoke_sessions",))  # disparam em ordem alfabética


# Outra instância da aplicação: configuração, conexões e memória próprias. Responde a etapa de cada código.
OTHER_PROCESS = """
import sys
from app.access.sessions import read_session
from app.config import ApiDatabase, load_access_settings, require_database_settings
from app.database.engine import Database
from app.runtime import run

async def main():
    database, settings = Database(require_database_settings(ApiDatabase)), load_access_settings()
    for line in sys.stdin:
        print((await read_session(database, settings, line.strip())).step.value, flush=True)
    await database.close()

run(main())
"""


class OtherProcessTests(SessionTestCase, ProcessTestCase):
    async def test_revocation_in_one_process_is_valid_in_the_other(self):
        other = subprocess.Popen(  # noqa: ASYNC220, S603 (só o texto acima)
            [sys.executable, "-c", OTHER_PROCESS],
            cwd=self.folder,
            env=self.environment,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            encoding="utf-8",
        )
        self.addCleanup(other.stdout.close)
        self.addCleanup(other.stdin.close)
        self.addCleanup(self.kill, other)

        async def ask(token: str) -> str:
            other.stdin.write(token + "\n")
            other.stdin.flush()
            return (await asyncio.wait_for(asyncio.to_thread(other.stdout.readline), 30)).strip()

        seller, manager, owner = await self.enter(FABIO, A), await self.enter(FABIO, B), await self.enter(ANA)
        self.assertEqual([await ask(token) for token in (seller, manager, owner)], ["ready"] * 3)
        self.query(PROMOTE, FABIO, A)
        self.assertEqual([await ask(token) for token in (seller, manager)], ["ended", "ready"])
        changed = await self.choose(owner, A)
        self.assertEqual([await ask(token) for token in (owner, changed.token)], ["none", "ready"])
        await self.leave(changed.token)
        self.assertEqual(await ask(changed.token), "ended")


def patch_confirmation(confirmed: list):
    return patch.object(sessions, "confirm_password", AsyncMock(side_effect=confirmed))


if __name__ == "__main__":
    unittest.main()
