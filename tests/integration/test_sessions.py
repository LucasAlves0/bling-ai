"""Sessões no PostgreSQL real: abertura, prazos, revogação, troca de código e isolamento.

O tempo é controlado recuando as datas gravadas; nenhum teste espera um prazo de verdade.
"""

import logging
import traceback
import unittest
import uuid
from datetime import timedelta
from unittest.mock import patch

import psycopg
from access_support import BRUNO, CARLA, HUGO
from invitation_support import DAY, PASSWORD, WRONG
from session_support import ANA, FABIO, SETTINGS, A, B, SessionTestCase
from sqlalchemy import text, update

from app.access import invitations, passwords, sessions
from app.access.accounts import SignInRefused, TooManyAttempts
from app.access.actions import AccountAction, Action
from app.access.audit import audited
from app.access.context import ContextOver, available_companies, company_transaction
from app.access.permissions import AccessDenied, Role
from app.access.sessions import ReauthenticationRequired, SessionIncomplete, SignOut, Step
from app.access.tokens import hash_token
from app.config import AccessSettings, ApiDatabase
from app.database.errors import DatabaseFailure, DatabaseUnavailable
from app.database.models import CompanyMembership

NOBODY = uuid.uuid4()
OPEN = (
    "SELECT open_session(:e, :h, NULL, clock_timestamp(), sha256('x'), NULL, false, NULL, {}, 30, 60, "
    "gen_random_uuid())"
)


class OpeningTests(SessionTestCase):
    async def test_only_one_company_needs_no_choice(self):
        opened = await sessions.open_session(self.database, SETTINGS, " ANA@demo.example ", PASSWORD)
        self.assertEqual(opened.step, Step.READY)
        current = await self.read(opened.token)
        identity = current.identity()
        self.assertEqual((identity.user_id, identity.company_id), (ANA, A))
        self.assertTrue(current.password_is_recent)
        async with company_transaction(self.database, identity) as operation:
            self.assertEqual(operation.access.role, Role.OWNER)

    async def test_several_companies_wait_for_the_choice(self):
        token = await self.enter(FABIO)
        current = await self.read(token)
        self.assertEqual((current.step, current.user_id, current.company_id), (Step.COMPANY, FABIO, None))
        with self.assertRaises(SessionIncomplete):
            current.identity()
        self.assertEqual({row.id for row in await available_companies(self.database, current.user_id)}, {A, B})

    async def test_without_a_company_the_session_never_becomes_ready(self):
        self.query("UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s", HUGO)
        token = await self.enter(HUGO)
        self.assertEqual(await self.step(token), Step.COMPANY)
        for company in (A, B):
            self.assertIsNone(await self.choose(token, company))
        self.assertEqual(await self.step(token), Step.COMPANY)
        self.assertEqual(await self.leave(token), SignOut.CLOSED)

    async def test_only_the_hash_is_stored(self):
        opened = await sessions.open_session(self.database, SETTINGS, self.email(ANA), PASSWORD)
        self.assertEqual((len(opened.token), "token" in repr(opened)), (43, False))
        self.assertEqual(self.row(opened.token, "token_hash")[0], hash_token(opened.token))
        with psycopg.connect(**self.admin_connection()) as connection:
            for table in ("sessions", "account_events"):
                stored = str(connection.execute(f"SELECT t::text FROM {table} t").fetchall())  # noqa: S608
                self.assertNotIn(opened.token, stored)

    async def test_wrong_password_and_blocked_account_open_nothing(self):
        for person, password in ((ANA, WRONG), (CARLA, PASSWORD)):
            with self.assertRaises(SignInRefused):
                await sessions.open_session(self.database, SETTINGS, self.email(person), password)
        self.query("UPDATE users SET deactivated_at = now() WHERE id = %s", BRUNO)
        with self.assertRaises(SignInRefused):
            await sessions.open_session(self.database, SETTINGS, self.email(BRUNO), PASSWORD)
        self.assertEqual(self.value("SELECT count(*) FROM sessions"), 0)
        # A resposta é uma só; a trilha, que a pessoa não vê, guarda cada recusa.
        for person in (ANA, CARLA, BRUNO):
            self.assertEqual(self.trail(person), [("session.opened", "denied")])

    async def test_database_demands_the_verified_password(self):
        """Uma rota com defeito não abre uma sessão só com o e-mail de alguém."""
        opening = text(OPEN.format(12))
        for wrong in ("$argon2id$outro", None):
            async with self.database.transaction() as session:
                values = {"e": self.email(ANA), "h": wrong}
                self.assertIsNone(await session.scalar(opening, values))
        self.assertEqual(self.value("SELECT count(*) FROM sessions"), 0)

    async def test_success_forgets_the_attempts_and_renews_the_hash(self):
        with self.assertRaises(SignInRefused):
            await sessions.open_session(self.database, SETTINGS, self.email(ANA), WRONG)
        old = self.value("SELECT password_hash FROM user_credentials WHERE user_id = %s", ANA)
        with patch.object(passwords, "needs_renewal", return_value=True):
            await self.enter(ANA)
        self.assertNotEqual(self.value("SELECT password_hash FROM user_credentials WHERE user_id = %s", ANA), old)
        self.assertEqual(self.value("SELECT count(*) FROM password_attempts"), 0)
        await self.enter(ANA)  # a senha continua a mesma

    async def test_waiting_time_is_respected(self):
        for _ in range(3):
            with self.assertRaises(SignInRefused):
                await sessions.open_session(self.database, SETTINGS, self.email(ANA), WRONG)
        with self.assertRaises(TooManyAttempts):
            await self.enter(ANA)

    async def test_known_code_cannot_be_planted(self):
        """Fixação: um código escolhido por outra pessoa não vira sessão, nem antes nem depois do login."""
        planted = "a" * 43
        self.assertEqual(await self.step(planted), Step.NONE)
        first, second = await self.enter(ANA), await self.enter(ANA)
        self.assertEqual(len({planted, first, second}), 3)
        self.assertEqual(await self.step(planted), Step.NONE)

    async def test_interrupted_opening_leaves_nothing(self):
        """A conexão cai depois de tudo pronto e antes da confirmação: ou existe inteira, ou não existe."""
        with self.assertRaisesRegex(RuntimeError, "queda"):
            async with self.database.transaction() as session:
                await session.execute(
                    text(OPEN.format(12)),
                    {"e": self.email(ANA), "h": self.value("SELECT password_hash FROM user_credentials LIMIT 1")},
                )
                raise RuntimeError("queda simulada")
        self.assertEqual(self.value("SELECT count(*) FROM sessions"), 0)
        self.assertEqual(self.trail(ANA), [])

    def admin_connection(self) -> dict:
        from app.config import AdminDatabase

        return self.settings(AdminDatabase).connection("conferencia")


class DeadlineTests(SessionTestCase):
    async def test_inactivity_follows_the_current_role(self):
        owner, seller = await self.enter(ANA), await self.enter(FABIO, A)
        manager, choosing = await self.enter(FABIO, B), await self.enter(FABIO)
        # Um minuto antes e no próprio limite. Sem empresa, vale o prazo menor.
        for token, limit in ((owner, 30), (manager, 30), (choosing, 30), (seller, 60)):
            with self.subTest(limit=limit):
                self.age(token, idle=limit - 1)
                self.assertTrue((await self.step(token)).alive)
                self.age(token, idle=limit)
                self.assertEqual(await self.step(token), Step.EXPIRED)
                self.assertEqual(self.reason(token), "idle")

    async def test_configured_limits_are_used_and_have_a_ceiling(self):
        token = await self.enter(ANA)
        self.age(token, idle=10)
        short = AccessSettings(_env_file=None, idle_minutes=10)
        self.assertEqual((await sessions.read_session(self.database, short, token)).step, Step.EXPIRED)
        # O banco não aceita um limite maior nem ausente, mesmo que a aplicação erre.
        for limit in (9999, None):
            token = await self.enter(ANA)
            self.age(token, idle=60)
            async with self.database.transaction() as session:
                reading = text("SELECT step FROM read_session(:t, true, :limit, :limit)")
                found = await session.scalar(reading, {"t": hash_token(token), "limit": limit})
            self.assertEqual(found, "expired")

    async def test_expired_by_inactivity_does_not_come_back(self):
        token = await self.enter(ANA)
        self.age(token, idle=31)
        self.assertEqual(await self.step(token), Step.EXPIRED)
        self.query("UPDATE sessions SET last_activity_at = clock_timestamp()")
        self.assertEqual((await self.read(token)).step, Step.EXPIRED)

    async def test_continuous_use_does_not_pass_the_total_time(self):
        token = await self.enter(ANA)
        deadline = self.row(token, "expires_at")[0]
        for minutes in (100, 400, 719):
            self.age(token, idle=5, total=minutes)
            self.assertEqual((await self.read(token)).step, Step.READY)
        self.age(token, idle=0, total=720)
        self.assertEqual((await self.read(token)).step, Step.EXPIRED)
        self.assertIsNone(self.reason(token))  # o prazo sozinho basta; não há o que gravar
        self.assertLessEqual(deadline - self.row(token, "created_at")[0], timedelta(hours=25))

    async def test_only_the_person_prolongs_the_session(self):
        token = await self.enter(ANA)
        for activity, renewed in ((False, False), (True, True)):
            self.age(token, idle=20)
            before = self.row(token, "last_activity_at, expires_at")
            await self.read(token, activity)
            after = self.row(token, "last_activity_at, expires_at")
            self.assertEqual(after[0] > before[0], renewed)
            self.assertEqual(after[1], before[1])  # a atividade nunca muda o prazo total

    async def test_activity_is_written_at_most_once_a_minute(self):
        token = await self.enter(ANA)
        written = "SELECT xmin::text FROM sessions WHERE token_hash = %s"
        first = self.value(written, hash_token(token))
        for _ in range(3):
            await self.read(token)
        self.assertEqual(self.value(written, hash_token(token)), first)
        self.age(token, idle=2)
        changed = self.value(written, hash_token(token))
        await self.read(token)
        self.assertNotEqual(self.value(written, hash_token(token)), changed)

    async def test_database_refuses_impossible_dates(self):
        with self.assertRaises(DatabaseFailure) as caught:
            async with self.database.transaction() as session:
                await session.execute(
                    text(OPEN.format(13)),
                    {
                        "e": self.email(ANA),
                        "h": self.value("SELECT password_hash FROM user_credentials WHERE user_id = %s", ANA),
                    },
                )
        self.assertEqual(caught.exception.constraint, "ck_sessions_expires_soon")
        token = await self.enter(ANA)
        for change, rule in (
            ("ended_at = now()", "ended_with_reason"),
            ("end_reason = 'idle'", "ended_with_reason"),
            ("ended_at = now(), end_reason = 'texto'", "end_reason_known"),
            ("token_hash = 'codigo'", "token_is_hashed"),
            ("last_activity_at = expires_at + interval '1 second'", "activity_within_lifetime"),
            ("password_confirmed_at = created_at - interval '1 second'", "confirmed_after_opening"),
            ("retired_token_hashes = ARRAY[sha256('x')]", "retired_with_time"),
            ("idle_minutes = 61", "idle_limit_allowed"),
        ):
            with self.subTest(change=change), self.assertRaisesRegex(psycopg.errors.CheckViolation, rule):
                self.query(f"UPDATE sessions SET {change}")  # noqa: S608
        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            self.query("UPDATE sessions SET company_id = %s", B)  # Ana não participa de B
        self.assertEqual(await self.step(token), Step.READY)

    async def test_recent_password_becomes_old(self):
        token = await self.enter(ANA)
        for minutes, recent in ((9, True), (11, False)):
            self.age(token, total=minutes)
            self.assertIs((await self.read(token)).password_is_recent, recent)

    async def test_old_sessions_are_cleaned_and_the_trail_stays(self):
        old, recent = await self.enter(ANA), await self.enter(ANA)
        self.age(old, total=36 * 60 + 1)
        self.age(recent, total=36 * 60 - 1)
        before = self.trail(ANA)
        current = await self.enter(FABIO)
        self.assertEqual(self.value("SELECT count(*) FROM sessions"), 2)
        self.assertEqual(await self.steps(old, recent, current), [Step.NONE, Step.EXPIRED, Step.COMPANY])
        self.assertEqual(self.trail(ANA), before)


class ChoiceTests(SessionTestCase):
    async def test_choosing_changes_the_code_and_keeps_the_deadline(self):
        first = await self.enter(FABIO)
        self.age(first, idle=3, total=300)
        session, deadline, confirmed = self.row(first, "id, expires_at, password_confirmed_at")
        second = await self.choose(first, A)
        third = await self.choose(second.token, B)
        self.assertEqual((second.step, third.step), (Step.READY, Step.READY))
        self.assertEqual(len({first, second.token, third.token}), 3)
        self.assertEqual(await self.steps(first, second.token, third.token), [Step.NONE, Step.NONE, Step.READY])
        self.assertEqual(self.row(third.token, "id, expires_at, password_confirmed_at"), (session, deadline, confirmed))
        self.assertEqual((await self.read(third.token)).identity().company_id, B)

    async def test_companies_out_of_reach_have_the_same_answer(self):
        self.query("UPDATE companies SET deactivated_at = now() WHERE id = %s", B)
        ana, fabio = await self.enter(ANA), await self.enter(FABIO)
        for token, company in ((ana, B), (ana, NOBODY), (fabio, B)):
            step = await self.step(token)
            with self.assertLogs("app.access", "WARNING"):
                self.assertIsNone(await self.choose(token, company))
            self.assertEqual(await self.step(token), step)  # a recusa não muda nem encerra a sessão
        self.assertEqual(self.trail(ANA)[1:], [("session.company_chosen", "denied")] * 2)

    async def test_session_that_ended_cannot_choose(self):
        idle, closed, late = [await self.enter(FABIO) for _ in range(3)]
        self.age(idle, idle=30)
        self.age(late, total=720)
        await self.leave(closed)
        for token, step in (
            (idle, Step.EXPIRED),
            (late, Step.EXPIRED),
            (closed, Step.ENDED),
            ("b" * 43, Step.NONE),
            ("curto", Step.NONE),
        ):
            with self.assertRaises(SessionIncomplete) as caught:
                await self.choose(token, A)
            self.assertIs(caught.exception.step, step)

    async def test_code_must_really_change(self):
        token = await self.enter(FABIO)
        for replacement in (hash_token(token), None):
            with self.assertRaises(DatabaseFailure):
                async with self.database.transaction() as session:
                    await session.execute(
                        text("SELECT choose_company(:t, :r, :c, 30, 60, gen_random_uuid())"),
                        {"t": hash_token(token), "r": replacement, "c": A},
                    )

    async def test_data_of_one_company_never_appears_in_the_other(self):
        token = await self.enter(FABIO, A)
        seen = {}
        for company in (A, B):
            if company is B:
                token = (await self.choose(token, B)).token
            async with company_transaction(self.database, (await self.read(token)).identity()) as operation:
                seen[company] = set(await operation.session.scalars(text("SELECT company_id FROM units")))
                self.assertEqual(operation.access.role, {A: Role.SELLER, B: Role.MANAGER}[company])
        self.assertEqual(seen, {A: {A}, B: {B}})


class ReauthenticationTests(SessionTestCase):
    """Fábio está em B quando algo muda em A. Só uma senha conferida depois da mudança abre A."""

    LINK = "UPDATE company_memberships SET {} WHERE user_id = %s AND company_id = %s"

    def change(self, statement: str, person: uuid.UUID = FABIO, company: uuid.UUID = A) -> None:
        self.query(self.LINK.format(statement), person, company)  # noqa: S608

    async def refused(self, token: str, company: uuid.UUID) -> None:
        before = self.row(token, "*")
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(ReauthenticationRequired):
            await self.choose(token, company)
        self.assertEqual(self.row(token, "*"), before)  # nem o código, nem a empresa, nem a atividade

    async def test_old_session_needs_a_new_password_after_each_change(self):
        for name, statements in (
            ("promoção", ("role = 'admin'",)),
            ("rebaixamento", ("role = 'seller'",)),
            ("recontratação", ("deactivated_at = now()", "deactivated_at = NULL")),
        ):
            token = await self.enter(FABIO, B)
            self.age(token, idle=5)
            for statement in statements:
                self.change(statement)
            with self.subTest(name=name):
                await self.refused(token, A)
                self.assertEqual((await self.read(token)).identity().company_id, B)
                self.assertEqual((await self.choose(await self.enter(FABIO), A)).step, Step.READY)
                self.assertEqual((await self.choose(token, B)).step, Step.READY)

    async def test_first_link_is_newer_than_the_session(self):
        token = await self.enter(ANA)
        self.join(ANA, B, "seller")
        await self.refused(token, B)
        self.assertEqual(await self.step(token), Step.READY)  # a empresa em que ela já estava
        self.assertEqual((await self.choose(await self.enter(ANA), B)).step, Step.READY)
        self.assertEqual(self.trail(ANA).count(("session.company_chosen", "denied")), 1)

    async def test_dismissed_person_gets_the_same_answer_as_anyone_else(self):
        """Pedir a senha de novo contaria que o vínculo existe, ou existiu."""
        token = await self.enter(FABIO, B)
        self.change("deactivated_at = now()")
        self.assertIsNone(await self.choose(token, A))

    async def test_reactivated_company_does_not_ask_again(self):
        """Nada mudou sobre a pessoa. As sessões que estavam em A continuam encerradas."""
        in_a, in_b = await self.enter(FABIO, A), await self.enter(FABIO, B)
        for value in ("now()", "NULL"):
            self.query(f"UPDATE companies SET deactivated_at = {value} WHERE id = %s", A)  # noqa: S608
        self.assertEqual((await self.choose(in_b, A)).step, Step.READY)
        self.assertEqual(await self.step(in_a), Step.ENDED)

    async def test_only_changes_of_access_move_the_date(self):
        since = "SELECT access_since FROM company_memberships WHERE user_id = %s AND company_id = %s"
        before = self.value(since, FABIO, A)
        for statement in (
            "can_curate = true, updated_at = now()",
            "role = role",
            "access_since = '-infinity'",  # nem o administrador a faz recuar
        ):
            self.change(statement)
            with self.subTest(statement=statement):
                self.assertEqual(self.value(since, FABIO, A), before)
        for statement in ("role = 'admin', access_since = '-infinity'", "deactivated_at = now(), can_curate = false"):
            self.change(statement)
            self.assertGreater(self.value(since, FABIO, A), before)
        self.change("access_since = 'infinity'")  # só avança, e sempre para agora
        moved = self.value(since, FABIO, A)
        self.assertTrue(self.value(f"SELECT ({since}) <= clock_timestamp()", FABIO, A))
        self.change("deactivated_at = now() - interval '1 day'")  # já estava desligado
        self.assertEqual(self.value(since, FABIO, A), moved)

    async def test_same_instant_asks_for_the_password_again(self):
        """Não dá para saber o que veio antes. Um microssegundo depois já basta."""
        same, after = await self.enter(FABIO, B), await self.enter(FABIO, B)
        self.change("role = 'admin'")
        for token, extra in ((same, 0), (after, 1)):
            self.query(
                "UPDATE sessions SET last_activity_at = clock_timestamp(), password_confirmed_at = "
                "(SELECT access_since FROM company_memberships WHERE user_id = %s AND company_id = %s) "
                "+ %s * interval '1 microsecond' WHERE token_hash = %s",
                FABIO,
                A,
                extra,
                hash_token(token),
            )
        await self.refused(same, A)
        self.assertEqual((await self.choose(after, A)).step, Step.READY)

    async def test_undone_change_asks_nothing(self):
        token = await self.enter(ANA)
        self.join(ANA, B, "seller")
        fabio = await self.enter(FABIO, B)
        with self.assertRaisesRegex(psycopg.errors.CheckViolation, "sem proprietário"):
            self.change("role = 'seller'", ANA)
        with self.assertRaisesRegex(psycopg.errors.CheckViolation, "costs_allowed"):
            self.change("role = 'seller', can_view_costs = true")
        self.assertEqual((await self.choose(token, A)).step, Step.READY)
        self.assertEqual((await self.choose(fabio, A)).step, Step.READY)

    async def test_session_is_refused_even_if_the_trigger_fails(self):
        """Desligar e recontratar com o gatilho parado não devolve a sessão antiga."""
        token = await self.enter(BRUNO)
        self.query("ALTER TABLE company_memberships DISABLE TRIGGER revoke_sessions")
        for value in ("now()", "NULL"):
            self.change(f"deactivated_at = {value}", BRUNO)
        self.assertEqual((self.reason(token), await self.step(token)), (None, Step.ENDED))
        self.assertEqual(await self.leave(token), SignOut.ENDED)


class RevocationTests(SessionTestCase):
    def change(self, statement: str, *parameters) -> None:
        self.query(f"UPDATE company_memberships SET {statement} WHERE user_id = %s AND company_id = %s", *parameters)  # noqa: S608

    async def open_everything(self) -> tuple[str, str, str, str]:
        """Fábio em A, em B e sem escolher, e Ana em A."""
        return await self.enter(FABIO, A), await self.enter(FABIO, B), await self.enter(FABIO), await self.enter(ANA)

    async def test_promotion_demotion_and_dismissal_end_what_they_affect(self):
        for statement, undo in (
            ("role = 'manager'", "role = 'seller'"),
            ("role = 'seller'", "role = 'seller'"),
            ("deactivated_at = now()", "deactivated_at = NULL"),
        ):
            if statement == "role = 'seller'":
                self.change("role = 'admin'", FABIO, A)
            tokens = await self.open_everything()
            self.change(statement, FABIO, A)
            with self.subTest(statement=statement):
                self.assertEqual(await self.steps(*tokens), [Step.ENDED, Step.READY, Step.ENDED, Step.READY])
                self.assertEqual(self.reason(tokens[0]), "access_changed")
            self.change(undo, FABIO, A)

    async def test_what_does_not_change_the_access_keeps_the_session(self):
        tokens = await self.open_everything()
        self.change("can_curate = true, updated_at = now()", FABIO, A)
        self.change("role = role", FABIO, A)
        self.query("UPDATE users SET name = 'Outro' WHERE id = %s", FABIO)
        self.query("UPDATE companies SET name = 'Outra' WHERE id = %s", A)
        self.assertEqual(await self.steps(*tokens), [Step.READY, Step.READY, Step.COMPANY, Step.READY])

    async def test_blocked_account_loses_everything_everywhere(self):
        tokens = await self.open_everything()
        self.query("UPDATE users SET deactivated_at = now() WHERE id = %s", FABIO)
        self.assertEqual(await self.steps(*tokens), [Step.ENDED] * 3 + [Step.READY])
        self.query("UPDATE users SET deactivated_at = NULL WHERE id = %s", FABIO)
        self.assertEqual(await self.steps(*tokens), [Step.ENDED] * 3 + [Step.READY])

    async def test_deactivated_company_ends_only_its_sessions(self):
        tokens = await self.open_everything()
        self.query("UPDATE companies SET deactivated_at = now() WHERE id = %s", A)
        self.query("UPDATE companies SET deactivated_at = NULL WHERE id = %s", A)
        self.assertEqual(await self.steps(*tokens), [Step.ENDED, Step.READY, Step.COMPANY, Step.ENDED])

    async def test_hired_again_on_the_same_day_by_a_new_invitation(self):
        """Pelo caminho real: a administração desliga, convida de novo, e a pessoa aceita."""
        in_a, in_b, choosing, _ = await self.open_everything()
        ana = (await self.read(await self.enter(ANA))).identity()
        async with audited(self.database, ana, Action.MEMBERSHIP_CHANGED, FABIO) as operation:
            await operation.session.execute(
                update(CompanyMembership)
                .where(CompanyMembership.user_id == FABIO, CompanyMembership.company_id == A)
                .values(deactivated_at=text("now()"))
            )
        # O mesmo número liga a mudança, na trilha da empresa, às sessões que ela encerrou.
        revoked = "SELECT count(*) FROM account_events WHERE action = 'session.revoked' AND correlation_id = %s"
        self.assertEqual(self.value(revoked, ana.correlation_id), 2)
        self.assertIsNone(await self.choose(in_b, A))
        issued = await self.mailed(
            await invitations.issue(self.database, ana, self.email(FABIO), Role.SELLER, ["Norte"], DAY)
        )
        self.assertEqual(await self.accept(issued, PASSWORD, None), "accepted")
        self.assertEqual(self.link(FABIO)[:2], ("seller", True))
        self.assertEqual(await self.steps(in_a, choosing, in_b), [Step.ENDED, Step.ENDED, Step.READY])
        self.assertEqual(await self.step(await self.enter(FABIO, A)), Step.READY)
        # A sessão de B é de antes da recontratação: continua em B, e para A precisa de uma senha nova.
        with self.assertRaises(ReauthenticationRequired):
            await self.choose(in_b, A)
        self.assertEqual((await self.read(in_b)).identity().company_id, B)

    async def test_change_during_a_request_uses_the_new_role(self):
        """A sessão foi conferida, e o perfil muda antes da consulta: a sessão acabou, e com ela a operação."""
        identity = (await self.read(await self.enter(HUGO))).identity()
        self.change("role = 'seller'", HUGO, A)
        with self.assertRaises(ContextOver):
            async with company_transaction(self.database, identity):
                self.fail("O perfil antigo não pode continuar.")
        # O que só encerra algo já feito continua, com o perfil de agora.
        identity = identity.settling()
        async with company_transaction(self.database, identity) as operation:
            self.assertEqual(operation.access.role, Role.SELLER)
        self.change("deactivated_at = now()", HUGO, A)
        with self.assertRaises(AccessDenied):
            async with company_transaction(self.database, identity):
                self.fail("a consulta não pode começar")

    async def test_undone_change_does_not_end_the_session(self):
        token = await self.enter(ANA)
        with self.assertRaisesRegex(psycopg.errors.CheckViolation, "sem proprietário"):
            self.change("role = 'seller'", ANA, A)
        self.assertEqual((await self.step(token), self.reason(token)), (Step.READY, None))
        self.assertEqual(self.trail(ANA), [("session.opened", "succeeded")])

    async def test_link_is_checked_even_if_every_trigger_fails(self):
        """Sem nenhum gatilho, `access_since` também não muda: só a situação lida na hora recusa."""
        for table, row in (("company_memberships", "user_id"), ("companies", "id"), ("users", "id")):
            subject = A if table == "companies" else BRUNO
            token = await self.enter(BRUNO)
            self.query(f"ALTER TABLE {table} DISABLE TRIGGER USER")
            self.query(f"UPDATE {table} SET deactivated_at = now() WHERE {row} = %s", subject)  # noqa: S608
            with self.subTest(table=table):
                self.assertIsNone(self.reason(token))
                self.assertEqual(await self.step(token), Step.ENDED)
                # Quem pede para sair não pode voltar se o acesso voltar.
                self.assertEqual(await self.leave(token), SignOut.ENDED)
                self.assertEqual(self.reason(token), "access_changed")
            self.query(f"UPDATE {table} SET deactivated_at = NULL WHERE {row} = %s", subject)  # noqa: S608

    async def test_person_ends_one_or_all(self):
        in_a, in_b, choosing, ana = await self.open_everything()
        self.assertEqual(await self.leave(in_a), SignOut.CLOSED)
        self.assertEqual((await self.step(in_a), self.reason(in_a)), (Step.ENDED, "signed_out"))
        self.assertEqual(await self.leave_all(in_b), 2)
        self.assertEqual(await self.steps(in_b, choosing, ana), [Step.ENDED, Step.ENDED, Step.READY])
        # Repetir não faz nada, e um código encerrado não encerra os outros.
        other = await self.enter(FABIO, A)
        for token, found in ((in_a, SignOut.ENDED), (in_b, SignOut.ENDED), ("c" * 43, SignOut.NONE), ("curto", "none")):
            self.assertEqual(await self.leave(token), found)
            with self.assertRaises(SessionIncomplete):
                await self.leave_all(token)
        self.assertEqual(await self.step(other), Step.READY)

    async def test_future_password_change_can_end_every_session(self):
        """A função interna que as entregas 4.2.4 e 4.2.5 vão chamar. Sem pessoa nem empresa, não faz nada."""
        tokens = await self.open_everything()
        ending = "SELECT end_sessions(%s, %s, 'all_signed_out', 30, 60, gen_random_uuid())"
        self.assertEqual(self.value(ending, None, None), 0)
        self.assertEqual(self.value(ending, FABIO, None), 3)
        self.assertEqual(await self.steps(*tokens), [Step.ENDED] * 3 + [Step.READY])


class LeavingTests(SessionTestCase):
    """Sair só encerra o que ainda estava aberto, e diz o que encontrou."""

    CLOSED = ("session.closed", "succeeded")

    async def test_expired_session_is_not_recorded_as_signed_out(self):
        for name, idle, total, reason in (("inatividade", 31, 31, "idle"), ("prazo total", 5, 720, None)):
            token = await self.enter(ANA)
            self.age(token, idle=idle, total=total)
            before = self.row(token, "last_activity_at, expires_at")
            with self.subTest(name=name):
                self.assertEqual(await self.leave(token), SignOut.EXPIRED)
                self.assertEqual(await self.leave(token), SignOut.EXPIRED)
                self.assertEqual(self.reason(token), reason)
                self.assertEqual(self.row(token, "last_activity_at, expires_at"), before)
                self.assertEqual(await self.step(token), Step.EXPIRED)
        self.assertNotIn(self.CLOSED, self.trail(ANA))

    async def test_revoked_session_keeps_its_reason(self):
        token = await self.enter(BRUNO)
        self.query("UPDATE users SET deactivated_at = now() WHERE id = %s", BRUNO)
        recorded, ended = self.trail(BRUNO), self.row(token, "ended_at, end_reason")
        self.assertEqual(await self.leave(token), SignOut.ENDED)
        self.assertEqual((self.trail(BRUNO), self.row(token, "ended_at, end_reason")), (recorded, ended))

    async def test_leaving_everywhere_counts_only_open_sessions(self):
        current, idle, late, other = [await self.enter(FABIO, B) for _ in range(4)]
        self.age(idle, idle=31)
        self.age(late, idle=5, total=720)
        self.assertEqual(await self.leave_all(current), 2)
        reasons = [self.reason(token) for token in (current, idle, late, other)]
        self.assertEqual(reasons, ["all_signed_out", "idle", None, "all_signed_out"])

    async def test_limit_of_the_current_role_decides_who_was_still_open(self):
        """40 minutos parada: aberta para o vendedor em A, vencida para o gerente em B."""
        current, seller, manager = await self.enter(FABIO, B), await self.enter(FABIO, A), await self.enter(FABIO, B)
        for token in (seller, manager):
            self.age(token, idle=40)
        self.assertEqual(await self.leave_all(current), 2)
        self.assertEqual((self.reason(seller), self.reason(manager)), ("all_signed_out", "idle"))

    async def test_expired_code_does_not_close_the_others(self):
        other = await self.enter(FABIO, B)
        for idle, total in ((31, 31), (5, 720)):
            token = await self.enter(FABIO, B)
            self.age(token, idle=idle, total=total)
            with self.assertRaises(SessionIncomplete) as caught:
                await self.leave_all(token)
            self.assertIs(caught.exception.step, Step.EXPIRED)
        self.assertEqual(await self.step(other), Step.READY)

    async def test_revocation_does_not_claim_a_session_that_had_expired(self):
        """O gatilho usa o limite guardado ao entrar: 60 para o vendedor em A, 30 para o gerente em B."""
        change = "UPDATE company_memberships SET role = 'admin' WHERE user_id = %s AND company_id = %s"
        for company, limit in ((A, 60), (B, 30)):
            expired, current = await self.enter(FABIO, company), await self.enter(FABIO, company)
            self.age(expired, idle=limit)
            self.age(current, idle=limit - 1)
            self.query(change, FABIO, company)
            with self.subTest(limit=limit):
                self.assertEqual((self.reason(expired), self.reason(current)), ("idle", "access_changed"))
        self.assertEqual(self.trail(FABIO).count(("session.revoked", "succeeded")), 2)

    async def test_revocation_uses_the_configured_limit(self):
        short = AccessSettings(_env_file=None, idle_minutes=10)
        tokens = [(await sessions.open_session(self.database, short, self.email(HUGO), PASSWORD)).token for _ in "ab"]
        for token, idle in zip(tokens, (10, 9), strict=True):
            self.age(token, idle=idle)
        self.query("UPDATE users SET deactivated_at = now() WHERE id = %s", HUGO)
        self.assertEqual([self.reason(token) for token in tokens], ["idle", "access_changed"])

    async def test_interrupted_operations_leave_no_records(self):
        token = await self.enter(FABIO, A)
        before = self.trail(FABIO), self.row(token, "*")
        for statement in (
            "SELECT close_session(:token, 30, 60, gen_random_uuid())",
            "SELECT close_all_sessions(:token, 30, 60, gen_random_uuid())",
            f"SELECT choose_company(:token, sha256('novo'), '{B}', 30, 60, gen_random_uuid())",
        ):
            with self.subTest(statement=statement), self.assertRaisesRegex(RuntimeError, "queda"):
                async with self.database.transaction() as session:
                    await session.execute(text(statement), {"token": hash_token(token)})
                    raise RuntimeError("queda simulada")
            self.assertEqual((self.trail(FABIO), self.row(token, "*")), before)


class TrailTests(SessionTestCase):
    async def test_life_of_a_session_is_recorded(self):
        token = await self.enter(FABIO, A)
        await self.leave(token)
        await self.leave_all(await self.enter(FABIO, B))
        await self.enter(FABIO, A)
        self.query("UPDATE company_memberships SET role = 'manager' WHERE user_id = %s AND company_id = %s", FABIO, A)
        opened, chosen = ("session.opened", "succeeded"), ("session.company_chosen", "succeeded")
        expected = [
            *(opened, chosen, ("session.closed", "succeeded")),
            *(opened, chosen, ("session.all_closed", "succeeded")),
            *(opened, chosen, ("session.revoked", "succeeded")),
        ]
        self.assertEqual(self.trail(FABIO), expected)
        # Os demais estão em test_email_proof.py, test_factors.py, test_recovery.py e test_profile.py.
        others = {
            action for action in AccountAction if action.startswith(("email.", "factor.", "password.", "profile."))
        }
        self.assertEqual({action for action, _ in expected}, {action.value for action in set(AccountAction) - others})
        recorded = self.query("SELECT DISTINCT recorded_by FROM account_events ORDER BY 1")
        # O papel que fez a mudança, e não o dono da função que gravou.
        administrator = self.value("SELECT current_user")
        self.assertEqual(recorded, [("bling_ai_api",), (administrator,)])
        self.assertEqual(self.value("SELECT count(*) FROM audit_events"), 0)  # as trilhas não se misturam

    async def test_catalog_is_closed_and_the_same_in_the_code(self):
        rule = self.value(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'ck_account_events_action_known'"
        )
        for action in AccountAction:
            self.assertIn(f"'{action.value}'", rule)
        self.assertEqual(rule.count("'"), 2 * len(AccountAction))
        for action in ("ana.silva", "session.exploded", "unit.created"):
            with self.assertRaisesRegex(psycopg.errors.CheckViolation, "action_known"):
                self.query(
                    "INSERT INTO account_events (user_id, action, outcome, correlation_id) "
                    "VALUES (%s, %s, 'succeeded', gen_random_uuid())",
                    ANA,
                    action,
                )

    async def test_records_cannot_be_changed_even_by_the_administrator(self):
        await self.enter(ANA)
        for statement in (
            "UPDATE account_events SET outcome = 'denied'",
            "DELETE FROM account_events",
            "TRUNCATE account_events",
        ):
            with self.subTest(statement=statement), self.assertRaisesRegex(psycopg.Error, "só aceita acréscimos"):
                self.query(statement)

    async def test_permission_given_by_mistake_shows_nothing(self):
        await self.enter(ANA)
        self.query("GRANT SELECT ON sessions, account_events TO bling_ai_api")
        async with self.raw(ANA, A) as session:
            for table in ("sessions", "account_events"):
                self.assertEqual(await session.scalar(text(f"SELECT count(*) FROM {table}")), 0)  # noqa: S608
        policies = "SELECT count(*) FROM pg_policies WHERE tablename IN ('sessions', 'account_events')"
        self.assertEqual(self.value(policies), 0)

    async def test_logs_and_errors_carry_nothing_secret(self):
        email = self.email(FABIO)
        with self.assertLogs(level=logging.DEBUG) as logs:
            first = await sessions.open_session(self.database, SETTINGS, email, PASSWORD)
            second = await self.choose(first.token, A)
            await self.choose(second.token, NOBODY)
            await self.leave(second.token)
        shown = [*logs.output, repr(first), repr(second), repr(await self.read(second.token))]
        with self.assertRaises(DatabaseFailure) as caught:
            async with self.database.transaction() as session:
                await session.execute(
                    text("SELECT choose_company(:t, :t, :c, 30, 60, gen_random_uuid())"),
                    {"t": hash_token(first.token), "c": A},
                )
        shown += ["".join(traceback.format_exception(caught.exception)), caught.exception.diagnosis]
        for secret in (first.token, second.token, hash_token(first.token).hex(), PASSWORD, email):
            for line in shown:
                self.assertNotIn(secret, line)


class UnavailableTests(SessionTestCase):
    async def test_nothing_is_granted_without_the_database(self):
        token = await self.enter(ANA)
        unreachable = self.open(ApiDatabase, port=1)
        for operation in (
            lambda: self.read(token, database=unreachable),
            lambda: self.choose(token, A, unreachable),
            lambda: self.leave(token, unreachable),
            lambda: self.leave_all(token, unreachable),
            lambda: sessions.open_session(unreachable, SETTINGS, "ana@demo.example", PASSWORD),
        ):
            with self.assertRaises(DatabaseUnavailable):
                await operation()
        self.assertEqual(await self.step(token), Step.READY)  # a indisponibilidade não encerra ninguém

    async def test_session_works_again_when_the_database_returns(self):
        token = await self.enter(ANA)
        self.query(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = current_database() "
            "AND application_name = %s",
            "bling-ai",
        )
        self.assertEqual((await self.read(token)).step, Step.READY)


if __name__ == "__main__":
    unittest.main()
