"""Gestão de acesso com PostgreSQL real: quem muda quem, o que acaba junto e o que duas pessoas fazem ao mesmo tempo."""

import asyncio
import unittest
import uuid
from datetime import UTC, datetime, timedelta

import psycopg
from access_support import AURORA, BRUNO, CARLA, DAVI, ELISA, HUGO, REPARO, identity, unit
from invitation_support import DAY, PASSWORD, SETTINGS
from session_support import ANA, FABIO, A, B, SessionTestCase
from sqlalchemy import text
from test_session_routes import SessionRouteTestCase

from app.access import invitations, team, trail, units
from app.access.actions import Action
from app.access.audit import Outcome
from app.access.permissions import AccessDenied, Role
from app.access.sessions import ReauthenticationRequired, Step
from app.access.team import Desired, TeamChanged, TeamRefused
from app.config import AdminDatabase
from app.database.errors import DatabaseFailure

NORTE, DEPOSITO, SUL = unit(AURORA, "Norte"), unit(AURORA, "Depósito"), unit(REPARO, "Sul")


class TeamTestCase(SessionTestCase):
    def version(self, person: uuid.UUID, company=A) -> datetime:
        return self.value(
            "SELECT updated_at FROM company_memberships WHERE user_id = %s AND company_id = %s", person, company
        )

    def unit_version(self, unit_id: uuid.UUID) -> datetime:
        return self.value("SELECT updated_at FROM units WHERE id = %s", unit_id)

    async def change(self, actor, person, role=Role.SELLER, places=(NORTE,), company=A, **extras) -> team.Member:
        return await team.change_access(
            self.database,
            identity(actor, company),
            person,
            self.version(person, company),
            Desired(role, frozenset(places), **extras),
        )

    async def dismiss(self, actor, person, company=A) -> None:
        await team.dismiss(self.database, identity(actor, company), person, self.version(person, company))

    async def people(self, actor=ANA, company=A, **wanted) -> list[str]:
        found, _, _ = await team.list_people(self.database, identity(actor, company), **wanted)
        return [member.name.split()[0] for member in found]

    async def denied(self, call, error=AccessDenied) -> None:
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(error):
            await call


class ReadingTests(TeamTestCase):
    async def test_people_of_this_company_only(self):
        self.assertEqual(await self.people(), ["Ana", "Bruno", "Carla", "Fábio", "Hugo"])
        self.assertEqual(await self.people(DAVI, B), ["Davi", "Elisa", "Fábio", "Gabi"])
        for wanted, expected in (
            ({"search": "BRU"}, ["Bruno"]),
            ({"search": "hugo@demo"}, ["Hugo"]),
            ({"search": "%"}, []),  # um texto, e não um curinga
            ({"search": "a_a"}, []),
            ({"situation": team.Situation.INACTIVE}, ["Carla"]),
            ({"situation": team.Situation.ACTIVE, "role": Role.SELLER}, ["Fábio"]),
            ({"unit": SUL}, []),  # existe, mas é de outra empresa
            ({"page": 2}, []),
        ):
            with self.subTest(wanted=wanted):
                self.assertEqual(await self.people(**wanted), expected)

    async def test_pages(self):
        for number in range(team.PAGE):
            self.join(self.new_person(f"Pessoa{number:02}"), A, "seller")
        first, total, _ = await team.list_people(self.database, identity(ANA))
        second, _, _ = await team.list_people(self.database, identity(ANA), page=2)
        self.assertEqual((len(first), len(second), total), (team.PAGE, 5, team.PAGE + 5))
        self.assertEqual(len({member.id for member in [*first, *second]}), total)

    async def test_who_may_be_changed_by_whom(self):
        for actor, expected in ((ANA, {BRUNO, CARLA, FABIO, HUGO}), (HUGO, {BRUNO, CARLA, FABIO})):
            found, _, _ = await team.list_people(self.database, identity(actor))
            self.assertEqual({member.id for member in found if member.manageable}, expected)

    async def test_who_left_keeps_the_new_address_to_themselves(self):
        old, new = self.email(FABIO), "emprego.novo@demo.example"
        move = "UPDATE users SET email = %s, email_verified_at = clock_timestamp() WHERE id = %s"
        self.query(move, new, FABIO)  # ainda na empresa: quem administra acompanha
        self.assertEqual(await self.people(search="emprego"), ["Fábio"])
        self.query(move, old, FABIO)
        await self.dismiss(ANA, FABIO)
        self.assertEqual((await team.get_person(self.database, identity(ANA), FABIO)).email, old)
        self.query(move, new, FABIO)
        self.assertIsNone((await team.get_person(self.database, identity(ANA), FABIO)).email)
        self.assertEqual((await self.people(search="emprego"), await self.people(search="Fábio")), ([], ["Fábio"]))
        self.assertEqual((await team.get_person(self.database, identity(DAVI, B), FABIO)).email, new)  # onde ainda está

    async def test_others_do_not_read(self):
        for person in (BRUNO, FABIO):
            for call in (team.list_people, units.list_units, trail.list_events):
                with self.subTest(call=call.__name__), self.assertRaises(AccessDenied):
                    await call(self.database, identity(person))
        for person in (DAVI, uuid.uuid4()):  # de outra empresa, ou de nenhuma: a mesma resposta
            with self.assertRaises(AccessDenied):
                await team.get_person(self.database, identity(ANA), person)


class ChangeTests(TeamTestCase):
    async def test_administrator_manages_managers_and_sellers(self):
        changed = await self.change(HUGO, FABIO, Role.MANAGER, (NORTE,))
        self.assertEqual((changed.role, [place.name for place in changed.units]), (Role.MANAGER, ["Norte"]))
        self.assertEqual(self.link(FABIO), ("manager", True, False, False, ["Norte"]))
        self.assertEqual(self.link(FABIO, B)[0], "manager")
        self.assertEqual(
            [event[:2] for event in self.events(FABIO)],
            [("membership.units_changed", "succeeded"), ("membership.changed", "succeeded")],
        )

    async def test_nobody_reaches_who_is_above_beside_or_themselves(self):
        peer = self.new_person("Igor")
        self.join(peer, A, "admin")
        before = self.query("SELECT * FROM company_memberships ORDER BY user_id, company_id")
        for actor, target, company in (
            (HUGO, ANA, A),
            (HUGO, peer, A),
            (HUGO, HUGO, A),
            (ANA, ANA, A),
            (BRUNO, FABIO, A),
            (FABIO, FABIO, A),
        ):
            with self.subTest(actor=actor, target=target):
                await self.denied(self.change(actor, target, company=company))
                await self.denied(self.dismiss(actor, target, company))
                await self.denied(team.close_sessions(self.database, identity(actor, company), SETTINGS, target))
        # O identificador de quem só está em outra empresa, digitado à mão.
        await self.denied(
            team.dismiss(self.database, identity(ANA), DAVI, self.version(DAVI, B)),
        )
        self.assertEqual(self.query("SELECT * FROM company_memberships ORDER BY user_id, company_id"), before)
        self.assertEqual(self.value("SELECT count(*) FROM audit_events WHERE outcome = 'succeeded'"), 0)
        self.assertGreater(self.value("SELECT count(*) FROM audit_events WHERE outcome = 'denied'"), 10)

    async def test_administrator_does_not_create_an_equal(self):
        for role in (Role.ADMIN, Role.OWNER):
            await self.denied(self.change(HUGO, BRUNO, role, ()))
        await self.change(ANA, BRUNO, Role.ADMIN, ())
        self.assertEqual(self.link(BRUNO)[0], "admin")

    async def test_only_who_may_grants_the_extras(self):
        await self.denied(self.change(HUGO, BRUNO, Role.MANAGER, costs=True))
        await self.denied(self.change(HUGO, BRUNO, Role.MANAGER, curation=True))
        await self.change(ANA, BRUNO, Role.MANAGER, costs=True, curation=True)
        self.assertEqual(self.link(BRUNO)[2:4], (True, True))
        self.assertIn(("membership.permissions_changed", "succeeded", ANA), self.events(BRUNO))
        # Quem não concede pode manter o que já estava ligado, e pode retirar.
        await self.change(HUGO, BRUNO, Role.MANAGER, (DEPOSITO,), costs=True, curation=True)
        self.assertEqual(self.link(BRUNO)[2:4], (True, True))
        await self.change(HUGO, BRUNO, Role.MANAGER, (DEPOSITO,))
        self.assertEqual(self.link(BRUNO)[2:4], (False, False))
        # Depois que a proprietária lhe dá a curadoria, o administrador também a concede.
        await self.change(ANA, HUGO, Role.ADMIN, (), curation=True)
        await self.change(HUGO, FABIO, Role.SELLER, curation=True)
        await self.denied(self.change(ANA, FABIO, Role.SELLER, costs=True), TeamRefused)  # vendedor não recebe custos

    async def test_a_new_profile_starts_without_the_extras_of_the_old_one(self):
        await self.change(ANA, FABIO, Role.SELLER, curation=True)
        await self.denied(self.change(HUGO, FABIO, Role.MANAGER, curation=True))
        await self.change(HUGO, FABIO, Role.MANAGER)
        self.assertFalse(self.link(FABIO)[3])

    async def test_a_new_profile_ends_the_sessions_and_new_units_do_not(self):
        here, there = await self.enter(FABIO, A), await self.enter(FABIO, B)
        await self.change(ANA, FABIO, Role.SELLER, (NORTE, DEPOSITO))
        self.assertEqual(await self.steps(here, there), [Step.READY, Step.READY])
        await self.change(ANA, FABIO, Role.MANAGER)
        self.assertEqual(await self.steps(here, there), [Step.ENDED, Step.READY])

    async def test_decision_about_old_data_is_refused(self):
        seen = self.version(FABIO)
        desired = Desired(Role.SELLER, frozenset({NORTE}))
        await team.change_access(self.database, identity(ANA), FABIO, seen, desired)
        # Repetir o mesmo pedido depois de uma resposta perdida também cai aqui: nada acontece duas vezes.
        await self.denied(team.change_access(self.database, identity(ANA), FABIO, seen, desired), TeamChanged)
        await self.denied(team.dismiss(self.database, identity(ANA), FABIO, seen), TeamChanged)

    async def test_two_people_decide_at_once(self):
        seen = self.version(FABIO)
        with self.assertLogs("app.access", "WARNING"):
            results = await asyncio.gather(
                team.change_access(
                    self.database, identity(ANA), FABIO, seen, Desired(Role.MANAGER, frozenset({NORTE}))
                ),
                team.dismiss(self.database, identity(HUGO), FABIO, seen),
                return_exceptions=True,
            )
        self.assertEqual(
            sorted(type(result).__name__ for result in results if isinstance(result, Exception)), ["TeamChanged"]
        )

    async def test_managers_and_sellers_always_have_a_unit(self):
        for places in ((), (SUL,), (uuid.uuid4(),)):
            with self.subTest(places=places):
                await self.denied(self.change(ANA, FABIO, Role.SELLER, places), TeamRefused)
        await self.denied(self.change(ANA, HUGO, Role.MANAGER, ()), TeamRefused)
        # A regra também está no banco, para qualquer outro caminho da API.
        for statement in (
            "UPDATE unit_memberships SET deactivated_at = now() WHERE user_id = :person",
            "UPDATE units SET deactivated_at = now()",
        ):
            with self.subTest(statement=statement), self.assertRaises(DatabaseFailure) as caught:
                async with self.raw(ANA, A) as session:
                    await session.execute(text(statement), {"person": FABIO} if ":person" in statement else {})
            self.assertEqual(caught.exception.constraint, "member_keeps_a_unit")
        with self.assertRaises(DatabaseFailure):
            async with self.raw(ANA, A) as session:
                await session.execute(
                    text("UPDATE company_memberships SET role = 'seller' WHERE user_id = :person"), {"person": HUGO}
                )


class LastOwnerTests(TeamTestCase):
    async def test_two_owners_demoting_each_other(self):
        self.query("UPDATE company_memberships SET role = 'owner' WHERE user_id = %s AND company_id = %s", HUGO, A)
        with self.assertLogs("app.access", "WARNING"):
            results = await asyncio.gather(
                self.change(ANA, HUGO, Role.ADMIN, ()), self.change(HUGO, ANA, Role.ADMIN, ()), return_exceptions=True
            )
        # Quem esperou a vez já não era proprietário quando ela chegou.
        self.assertEqual([type(result) for result in results if isinstance(result, Exception)], [AccessDenied])
        owners = "SELECT count(*) FROM company_memberships WHERE company_id = %s AND role = 'owner'"
        self.assertEqual(self.value(owners, A), 1)

    async def test_nobody_acts_with_a_profile_lost_while_waiting(self):
        version = self.version(FABIO)
        async with self.raw(ANA, A) as session:
            await session.execute(text("SELECT lock_for_change(:person, NULL)"), {"person": HUGO})
            waiting = asyncio.create_task(team.dismiss(self.database, identity(HUGO), FABIO, version))
            await asyncio.sleep(0.3)
            self.assertFalse(waiting.done())
            await session.execute(
                text("UPDATE company_memberships SET deactivated_at = now() WHERE user_id = :person"), {"person": HUGO}
            )
        await self.denied(waiting)
        self.assertTrue(self.link(FABIO)[1])


class LeavingTests(TeamTestCase):
    async def test_the_end_of_the_access_is_only_of_this_company(self):
        await self.change(ANA, FABIO, Role.SELLER, curation=True)
        here, there = await self.enter(FABIO, A), await self.enter(FABIO, B)
        await self.dismiss(HUGO, FABIO)
        self.assertEqual(self.link(FABIO), ("seller", False, False, False, []))
        self.assertEqual(self.link(FABIO, B)[:2], ("manager", True))
        self.assertEqual(await self.steps(here, there), [Step.ENDED, Step.READY])
        self.assertIsNone(self.value("SELECT deactivated_at FROM users WHERE id = %s", FABIO))
        await self.denied(self.change(ANA, FABIO), TeamChanged)  # voltar não é uma edição

    async def test_coming_back_needs_an_invitation_and_brings_nothing_back(self):
        await self.change(ANA, FABIO, Role.SELLER, curation=True)
        old = await self.enter(FABIO, A)
        await self.dismiss(ANA, FABIO)
        invited = await self.issue(self.email(FABIO), units=("Depósito",))
        self.assertEqual(await self.accept(invited, password=PASSWORD, name=None), "accepted")
        self.assertEqual(self.link(FABIO), ("seller", True, False, False, ["Depósito"]))
        self.assertEqual(await self.step(old), Step.ENDED)

    async def test_sessions_closed_by_who_manages(self):
        here, there = await self.enter(FABIO, A), await self.enter(FABIO, B)
        choosing = await self.enter(FABIO)
        total = await team.close_sessions(self.database, identity(HUGO), SETTINGS, FABIO)
        self.assertEqual(total, 1)
        # A de outra empresa continua. A que ainda não escolheu nenhuma poderia entrar aqui: termina, sem ser contada.
        self.assertEqual(await self.steps(here, there, choosing), [Step.ENDED, Step.READY, Step.ENDED])
        self.assertIn(("membership.sessions_closed", "succeeded", HUGO), self.events(FABIO))
        self.assertTrue(self.link(FABIO)[1])

    async def test_session_of_another_company_does_not_come_back_without_the_password(self):
        there, other = await self.enter(FABIO, B), await self.enter(FABIO, B)
        self.assertEqual((await self.choose(other, A)).step, Step.READY)  # sem encerrar, a troca é direta
        before = self.version(FABIO)
        await team.close_sessions(self.database, identity(HUGO), SETTINGS, FABIO)
        with self.assertRaises(ReauthenticationRequired):
            await self.choose(there, A)
        self.assertEqual(await self.step(there), Step.READY)  # em B, nada muda
        self.assertEqual((await self.read(await self.enter(FABIO, A))).step, Step.READY)
        self.assertEqual(self.version(FABIO), before)  # o acesso é o mesmo: a tela de outra pessoa continua valendo

    async def test_sessions_of_who_already_left_are_not_reached(self):
        await self.dismiss(ANA, FABIO)
        choosing = await self.enter(FABIO, B)
        await self.denied(team.close_sessions(self.database, identity(HUGO), SETTINGS, FABIO), TeamChanged)
        with self.assertRaises(DatabaseFailure):
            async with self.raw(ANA, A) as session:
                await session.execute(
                    text("SELECT close_member_sessions(:person, 30, 60, gen_random_uuid())"), {"person": FABIO}
                )
        self.assertEqual(await self.step(choosing), Step.READY)

    async def test_ending_an_access_while_the_person_confirms_an_email(self):
        """As duas travam a pessoa antes das sessões. Na ordem contrária, o PostgreSQL desfaria uma delas."""
        for end in (
            lambda token: self.dismiss(ANA, FABIO),
            lambda token: self.leave(token),
        ):
            token = await self.enter(FABIO, B if self.link(FABIO)[1] is False else A)
            with psycopg.connect(**self.settings(AdminDatabase).connection("testes")) as confirming:
                await asyncio.to_thread(confirming.execute, "SELECT FROM users WHERE id = %s FOR UPDATE", [FABIO])
                ending = asyncio.create_task(end(token))
                with self.assertRaises(TimeoutError):
                    await asyncio.wait_for(asyncio.shield(ending), 0.5)
                await asyncio.to_thread(
                    confirming.execute, "SELECT FROM sessions WHERE user_id = %s FOR UPDATE", [FABIO]
                )
            await ending
            self.assertEqual(await self.step(token), Step.ENDED)

    async def test_the_database_repeats_who_may_close(self):
        for actor, company, target in ((HUGO, A, ANA), (HUGO, A, DAVI), (BRUNO, A, FABIO), (None, None, FABIO)):
            with self.subTest(actor=actor, target=target), self.assertRaises(DatabaseFailure) as caught:
                async with self.raw(actor, company) as session:
                    await session.execute(
                        text("SELECT close_member_sessions(:person, 30, 60, gen_random_uuid())"), {"person": target}
                    )
            self.assertEqual(caught.exception.sqlstate, "42501")


class UnitTests(TeamTestCase):
    async def deactivate(self, actor, unit_id) -> None:
        await units.deactivate_unit(self.database, identity(actor), unit_id, self.unit_version(unit_id))

    async def test_only_the_owner_changes_units(self):
        for call in (
            units.create_unit(self.database, identity(HUGO), "Leste"),
            units.rename_unit(self.database, identity(HUGO), NORTE, self.unit_version(NORTE), "Leste"),
            self.deactivate(HUGO, NORTE),
            units.rename_unit(self.database, identity(ANA), SUL, self.unit_version(SUL), "Leste"),
        ):
            await self.denied(call)
        await self.denied(self.deactivate(ANA, SUL))  # a recusa entra na trilha, mesmo sem poder citar a unidade
        self.assertEqual(
            self.query(
                "SELECT company_id, unit_id, outcome FROM audit_events WHERE resource_id = %s AND action = %s",
                SUL,
                "unit.deactivated",
            ),
            [(A, None, "denied")],
        )
        await units.rename_unit(self.database, identity(ANA), NORTE, self.unit_version(NORTE), " Leste ")
        self.assertEqual(self.value("SELECT name FROM units WHERE id = %s", NORTE), "Leste")
        for name, error in (("depósito", TeamRefused), ("x" * 121, None), ("a\nb", None)):
            with self.subTest(name=name):
                call = units.rename_unit(self.database, identity(ANA), NORTE, self.unit_version(NORTE), name)
                if error:
                    await self.denied(call, error)
                else:
                    with self.assertRaises(TeamRefused):
                        await call

    async def test_nobody_is_left_without_a_place(self):
        found = {place.name: place for place in await units.list_units(self.database, identity(ANA))}
        self.assertEqual(found["Depósito"].only_here, ("Fábio Exemplo",))
        with self.assertLogs("app.access", "WARNING"), self.assertRaisesRegex(TeamRefused, "Fábio Exemplo"):
            await self.deactivate(ANA, DEPOSITO)
        await self.change(ANA, FABIO, Role.SELLER, (NORTE, DEPOSITO))
        invited = await self.issue("nova@demo.example", units=("Depósito",))
        await self.deactivate(ANA, DEPOSITO)
        self.assertEqual((await team.get_person(self.database, identity(ANA), FABIO)).units[0].name, "Norte")
        # Um convite só para ela deixa de valer, e a lista diz isso.
        states = {row.email: row.state for row in await invitations.list_pending(self.database, identity(ANA))}
        self.assertEqual(states["nova@demo.example"], "withdrawn")
        self.assertEqual(self.status(invited), "pending")
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(TeamChanged):
            await self.deactivate(ANA, DEPOSITO)

    async def test_closing_a_unit_while_someone_is_taken_there(self):
        await self.change(ANA, FABIO, Role.SELLER, (NORTE,))
        await self.change(ANA, BRUNO, Role.MANAGER, (NORTE,))
        with self.assertLogs("app.access", "WARNING"):
            results = await asyncio.gather(
                self.deactivate(ANA, DEPOSITO),
                self.change(HUGO, FABIO, Role.SELLER, (DEPOSITO,)),
                return_exceptions=True,
            )
        self.assertEqual(len([result for result in results if isinstance(result, TeamRefused)]), 1, results)
        self.assertEqual(
            self.value(
                "SELECT count(*) FROM unit_memberships l JOIN units u ON u.id = l.unit_id WHERE l.user_id = %s "
                "AND l.company_id = %s AND l.deactivated_at IS NULL AND u.deactivated_at IS NULL",
                FABIO,
                A,
            ),
            1,
        )


class InvitationTests(TeamTestCase):
    async def test_by_identifier_and_only_within_reach(self):
        for_admin = await self.issue("admin@demo.example", Role.ADMIN, ())
        for_seller = await invitations.issue(
            self.database, identity(ANA), "nova@demo.example", Role.SELLER, [NORTE], DAY
        )
        with self.assertLogs("app.access", "WARNING"):
            for target in (for_admin.id, uuid.uuid4()):  # o de um perfil acima do dele parece não existir
                for call in (
                    invitations.cancel(self.database, identity(HUGO), target),
                    invitations.reissue(self.database, identity(HUGO), target, DAY),
                ):
                    with self.subTest(target=target), self.assertRaises(invitations.InvitationRefused):
                        await call
            with self.assertRaises(invitations.InvitationRefused):
                await invitations.issue(self.database, identity(ANA), "x@demo.example", Role.SELLER, [SUL], DAY)
        again = await invitations.reissue(self.database, identity(HUGO), for_seller.id, DAY)
        await invitations.cancel(self.database, identity(HUGO), again.id)
        self.assertEqual(
            [self.status(sent) for sent in (for_admin, for_seller, again)], ["pending", "replaced", "cancelled"]
        )


class TrailTests(TeamTestCase):
    async def test_filters_pages_and_names(self):
        await self.change(HUGO, FABIO, Role.SELLER)
        await self.denied(self.change(HUGO, ANA))
        await self.issue("admin@demo.example", Role.ADMIN, ())
        rows, more = await trail.list_events(self.database, identity(ANA))
        self.assertFalse(more)
        self.assertEqual(
            [(row.action, row.outcome, row.actor, row.target) for row in rows],
            [
                ("invitation.issued", "succeeded", "Ana Exemplo", "admin@demo.example"),
                ("membership.changed", "denied", "Hugo Exemplo", "Ana Exemplo"),
                ("membership.changed", "succeeded", "Hugo Exemplo", "Fábio Exemplo"),
                ("membership.units_changed", "succeeded", "Hugo Exemplo", "Fábio Exemplo"),
            ],
        )
        # O administrador vê que houve um convite, mas não para quem.
        mine, _ = await trail.list_events(self.database, identity(HUGO), action=Action.INVITATION_ISSUED)
        self.assertEqual([row.target for row in mine], [None])
        now = datetime.now(UTC)
        for wanted, expected in (
            ({"outcome": Outcome.DENIED}, 1),
            ({"action": Action.MEMBERSHIP_CHANGED}, 2),
            ({"since": now + timedelta(hours=1)}, 0),
            ({"until": now - timedelta(hours=1)}, 0),
            ({"since": now - timedelta(hours=1), "until": now + timedelta(hours=1)}, 4),
            ({"before": rows[1].id}, 2),
            ({"before": uuid.uuid4()}, 0),
        ):
            with self.subTest(wanted=wanted):
                self.assertEqual(len((await trail.list_events(self.database, identity(ANA), **wanted))[0]), expected)

    async def test_pages_do_not_repeat_when_something_new_happens(self):
        self.query(
            "INSERT INTO audit_events (company_id, action, resource_type, outcome, correlation_id) "
            "SELECT %s, 'unit.renamed', 'unit', 'succeeded', gen_random_uuid() FROM generate_series(1, 35)",
            A,
        )
        first, more = await trail.list_events(self.database, identity(ANA))
        await self.change(ANA, FABIO)
        second, last = await trail.list_events(self.database, identity(ANA), before=first[-1].id)
        self.assertEqual((len(first), more, len(second), last), (trail.PAGE, True, 5, False))
        self.assertFalse({row.id for row in first} & {row.id for row in second})

    async def test_nothing_from_another_company_or_from_the_account(self):
        await self.enter(ANA)  # fica em account_events
        await self.dismiss(DAVI, ELISA, B)
        self.assertEqual((await trail.list_events(self.database, identity(ANA)))[0], [])
        other = self.value("SELECT id FROM audit_events WHERE company_id = %s", B)
        self.assertEqual((await trail.list_events(self.database, identity(ANA), before=other))[0], [])

    async def test_action_and_record_are_one_thing(self):
        self.query("ALTER TABLE audit_events ADD CONSTRAINT quebrada CHECK (action <> 'membership.deactivated')")
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(DatabaseFailure):
            await self.dismiss(ANA, FABIO)
        self.assertTrue(self.link(FABIO)[1])


class TeamRouteTests(SessionRouteTestCase):
    async def test_everyday_flow_of_an_owner(self):
        owner = await self.signed_in()
        page = (await owner.post("/equipe/pessoas/consulta", situacao="active")).json()
        self.assertEqual((page["total"], page["pagina"], page["paginas"]), (4, 1, 1))
        self.assertEqual(
            page["concede"], {"perfis": ["owner", "admin", "manager", "seller"], "custos": True, "curadoria": True}
        )
        fabio = next(person for person in page["pessoas"] if person["id"] == str(FABIO))
        self.assertNotIn(REPARO, str(page))
        wanted = {
            "versao": fabio["versao"],
            "perfil": "seller",
            "unidades": [str(NORTE)],
            "custos": False,
            "curadoria": True,
        }
        changed = await owner.post(f"/equipe/pessoas/{FABIO}/acesso", **wanted)
        self.assertEqual((changed.status_code, changed.json()["curadoria"]), (200, True), changed.text)
        self.assertEqual((await owner.get(f"/equipe/pessoas/{FABIO}")).json(), changed.json())
        self.refused(await owner.post(f"/equipe/pessoas/{FABIO}/acesso", **wanted), 409, "nao_se_aplica")
        self.refused(
            await owner.post(
                f"/equipe/pessoas/{FABIO}/acesso", **wanted | {"versao": changed.json()["versao"], "unidades": []}
            ),
            422,
            "corrigir",
        )
        self.assertEqual((await owner.post(f"/equipe/pessoas/{FABIO}/sessoes/encerramento")).json(), {"encerradas": 0})
        gone = await owner.post(f"/equipe/pessoas/{FABIO}/desligamento", versao=changed.json()["versao"])
        self.assertEqual(gone.json(), {"resultado": "feito"})

        created = await owner.post("/equipe/unidades", nome=" Leste ")
        self.assertEqual((created.status_code, created.json()["nome"]), (201, "Leste"))
        line = next(item for item in (await owner.get("/equipe/unidades")).json() if item["nome"] == "Leste")
        renamed = await owner.post(f"/equipe/unidades/{line['id']}/nome", nome="Oeste", versao=line["versao"])
        self.assertEqual(renamed.status_code, 200)
        self.refused(
            await owner.post(f"/equipe/unidades/{line['id']}/desativacao", versao=line["versao"]), 409, "nao_se_aplica"
        )
        line = next(item for item in (await owner.get("/equipe/unidades")).json() if item["nome"] == "Oeste")
        self.assertEqual(
            (await owner.post(f"/equipe/unidades/{line['id']}/desativacao", versao=line["versao"])).status_code, 200
        )

        sent = await owner.post("/equipe/convites", email="nova@demo.example", perfil="seller", unidades=[str(NORTE)])
        self.assertEqual((sent.status_code, set(sent.json())), (201, {"id", "valido_ate"}))
        self.refused(
            await owner.post("/equipe/convites", email="nova@demo.example", perfil="seller", unidades=[str(NORTE)]),
            422,
            "corrigir",
        )
        again = await owner.post(f"/equipe/convites/{sent.json()['id']}/reenvio")
        waiting = (await owner.get("/equipe/convites")).json()
        self.assertEqual(
            [(item["id"], item["situacao"], item["envio"]) for item in waiting],
            [(again.json()["id"], "pending", "waiting")],
        )
        self.assertEqual((await owner.post(f"/equipe/convites/{again.json()['id']}/cancelamento")).status_code, 200)

        seen = (await owner.get("/equipe/auditoria?resultado=succeeded")).json()
        self.assertEqual(seen["registros"][0]["acao"], "invitation.cancelled")
        self.assertFalse(seen["continua"])
        self.assertEqual((await owner.get("/equipe/auditoria?de=2026-12-01")).status_code, 422)  # sem o fuso
        self.assertEqual((await owner.post("/equipe/pessoas/consulta", busca="\0")).status_code, 422)

    async def test_direct_requests_of_who_may_not(self):
        """Com o identificador certo e sem a tela: o botão escondido não é a proteção."""
        version = self.value(
            "SELECT updated_at FROM company_memberships WHERE user_id = %s AND company_id = %s", FABIO, A
        )
        body = {"versao": version.isoformat()}
        for person, company in ((BRUNO, A), (FABIO, A), (FABIO, B)):
            browser = await self.signed_in(person, company)
            for path in (f"/equipe/pessoas/{FABIO}/desligamento", f"/equipe/pessoas/{FABIO}/sessoes/encerramento"):
                self.refused(await browser.post(path, **body), 403, "sem_permissao")
        other = await self.signed_in(DAVI)  # proprietário, mas de outra empresa
        self.refused(await other.post(f"/equipe/pessoas/{ANA}/desligamento", **body), 403, "sem_permissao")
        self.refused(await other.get(f"/equipe/pessoas/{BRUNO}"), 403, "sem_permissao")
        admin = await self.signed_in(HUGO)
        self.refused(await admin.post(f"/equipe/pessoas/{ANA}/desligamento", **body), 403, "sem_permissao")
        self.refused(await admin.post("/equipe/unidades", nome="Leste"), 403, "sem_permissao")
        self.assertTrue(self.link(FABIO)[1] and self.link(ANA)[1])

    async def test_changing_an_access_asks_for_the_password_again(self):
        owner = await self.signed_in()
        version = self.value(
            "SELECT updated_at FROM company_memberships WHERE user_id = %s AND company_id = %s", FABIO, A
        )
        self.age(owner.code, total=11)
        path, body = f"/equipe/pessoas/{FABIO}/desligamento", {"versao": version.isoformat()}
        self.refused(await owner.post(path, **body), 403, "confirmar_senha")
        self.assertTrue(self.link(FABIO)[1])
        self.assertEqual((await owner.post(f"/equipe/pessoas/{FABIO}/sessoes/encerramento")).status_code, 200)

    async def test_company_without_the_connection_manages_its_people(self):
        owner = await self.signed_in(DAVI)
        view = (await owner.get("/sessao")).json()
        # "bling" também: é quem administra a empresa que a conecta pela primeira vez.
        may = {
            "pessoas",
            "unidades",
            "auditoria",
            "bling",
            "pedidos",
            "faturamento",
            "regras",
            "estoque",
            "operacoes",
            "curadoria",
            "sugestoes",
            "resultados",
            "assistente",
        } | {"compras", "financeiro", "fiscal", "clientes", "comissoes"}  # só o proprietário, por enquanto
        self.assertEqual(set(view["pode"]) - {"chat"}, may)
        self.assertEqual((await owner.post("/equipe/pessoas/consulta")).json()["total"], 4)
        orders = await owner.get("/pedidos/vendas?data_inicial=2026-12-01&data_final=2026-12-02")
        self.assertEqual(orders.status_code, 409)  # e ninguém recebe pedidos antes disso


if __name__ == "__main__":
    unittest.main()
