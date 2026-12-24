"""A trilha administrativa: o que é registrado, quem lê e o que não pode mudar."""

import asyncio
import re
import traceback
import unittest

from access_support import ANA, AURORA, BRUNO, CARLA, DAVI, FABIO, HUGO, A, AccessTestCase, B, identity, unit
from sqlalchemy import insert, select, text

from app.access.actions import Action
from app.access.audit import audited, record
from app.access.context import company_transaction
from app.access.permissions import Permission
from app.config import MigrationDatabase
from app.database.errors import DatabaseFailure
from app.database.models import AuditEvent, Unit

EVENTS = (
    "SELECT actor_id, company_id, unit_id, action, resource_id, outcome, correlation_id, recorded_by FROM audit_events"
)
NORTE = unit(AURORA, "Norte")
# Todas passavam pela regra anterior, que só conferia o formato.
IN_THE_OLD_FORMAT = "ana.silva", "senha.super_secreta", "unit.exploded", "company.renamed", "unit.renamed.ana"


class AuditTests(AccessTestCase):
    async def rename(self, who, name: str = "Norte 2") -> None:
        async with audited(self.database, who, Action.UNIT_RENAMED, NORTE, unit_id=NORTE) as operation:
            operation.access.require(Permission.MANAGE_UNITS)
            await operation.session.execute(text("UPDATE units SET name = :n WHERE id = :id"), {"n": name, "id": NORTE})

    def name_of_unit(self) -> str:
        return self.value("SELECT name FROM units WHERE id = %s", NORTE)

    async def test_result_is_recorded_whatever_it_is(self):
        ana, bruno = identity(ANA), identity(BRUNO)
        await self.rename(ana)
        with self.assertLogs("app.access", "WARNING") as logs, self.assertRaisesRegex(Exception, "permissão"):
            await self.rename(bruno, "Recusada")
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(DatabaseFailure):
            await self.rename(ana, " ")
        self.assertEqual(self.name_of_unit(), "Norte 2")
        # Só o que deu certo guarda a unidade: em uma recusa ou falha, ela talvez nem seja desta empresa.
        common = "unit.renamed", NORTE
        self.assertEqual(
            self.query(f"{EVENTS} ORDER BY id"),
            [
                (who.user_id, A, place, *common, outcome, who.correlation_id, "bling_ai_api")
                for who, place, outcome in (
                    (ana, NORTE, "succeeded"),
                    (bruno, None, "denied"),
                    (ana, None, "failed"),
                )
            ],
        )
        self.assertIn(str(bruno.correlation_id), "".join(logs.output))

    async def test_action_and_record_are_confirmed_together(self):
        with self.assertRaises(ValueError):
            async with company_transaction(self.database, identity(ANA)) as operation:
                await record(operation, Action.UNIT_RENAMED, NORTE)
                raise ValueError
        self.assertEqual(self.query(EVENTS), [])

    async def test_cancelled_operation_leaves_nothing(self):
        async def interrupted() -> None:
            async with audited(self.database, identity(ANA), Action.UNIT_CREATED) as operation:
                operation.session.add(Unit(company_id=A, name="Interrompida"))
                await operation.session.flush()
                started.set()
                await asyncio.sleep(30)

        started = asyncio.Event()
        request = asyncio.create_task(interrupted())
        await started.wait()
        request.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await request
        self.assertEqual((self.query(EVENTS), self.value("SELECT count(*) FROM units")), ([], 5))

    async def test_who_has_no_link_leaves_only_the_log(self):
        with self.assertLogs("app.access", "WARNING") as logs, self.assertRaisesRegex(Exception, "permissão"):
            await self.rename(identity(CARLA))
        self.assertIn("sem registro na trilha", "".join(logs.output))
        self.assertEqual(self.query(EVENTS), [])

    async def test_only_administrators_of_the_company_read_it(self):
        for actor, company in ((FABIO, A), (DAVI, B)):
            async with company_transaction(self.database, identity(actor, company)) as operation:
                await record(operation, Action.UNIT_RENAMED)
        for actor, company, expected in ((ANA, A, 1), (HUGO, A, 1), (BRUNO, A, 0), (FABIO, A, 0), (DAVI, B, 1)):
            async with self.raw(actor, company) as session:
                with self.subTest(actor=actor):
                    found = (await session.scalars(select(AuditEvent.company_id))).all()
                    self.assertEqual(found, [company] * expected)

    async def test_nobody_records_for_someone_else_or_chooses_the_date(self):
        values = {
            "company_id": A,
            "actor_id": ANA,
            "action": "unit.renamed",
            "resource_type": "unit",
            "outcome": "succeeded",
            "correlation_id": NORTE,
        }
        for change in ({"actor_id": BRUNO}, {"actor_id": None}, {"company_id": B}, {"recorded_by": "outro"}):
            with self.subTest(change=change), self.assertRaises(DatabaseFailure) as caught:
                async with self.raw(ANA, A) as session:
                    await session.execute(insert(AuditEvent).inline().values(values | change))
            self.assertEqual(caught.exception.sqlstate, "42501")

    async def test_database_accepts_exactly_the_catalog(self):
        """Sem o código no caminho. Se só um dos lados ganhar uma ação, a diferença aparece aqui."""
        values = {"company_id": A, "actor_id": ANA, "outcome": "succeeded", "correlation_id": NORTE}
        for action in Action:
            async with self.raw(ANA, A) as session:
                known = {"action": action.value, "resource_type": action.resource.value}
                await session.execute(insert(AuditEvent).inline().values(values | known))
        rule = self.value(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'ck_audit_events_action_known'"
        )
        self.assertEqual(set(re.findall(r"'([^']+)'", rule)), {action.value for action in Action})

        good = {"action": "unit.renamed", "resource_type": "unit"}
        for change, constraint in (
            *(({"action": value}, "action_known") for value in IN_THE_OLD_FORMAT),
            ({"action": "Ana entrou"}, "action_known"),
            *(({"resource_type": value}, "resource_type_matches") for value in ("ana", "senha_secreta", "company")),
            ({"outcome": "talvez"}, "outcome_known"),
        ):
            with self.subTest(change=change), self.assertRaises(DatabaseFailure) as caught:
                async with self.raw(ANA, A) as session:
                    await session.execute(insert(AuditEvent).inline().values(values | good | change))
            self.assertEqual(caught.exception.constraint, f"ck_audit_events_{constraint}")
        self.assertEqual(self.value("SELECT count(*) FROM audit_events"), len(Action))

    async def test_unknown_action_stops_before_any_log_or_change(self):
        # A última existe no catálogo, mas como texto solto: aceitar textos reabriria a porta.
        for value in (*IN_THE_OLD_FORMAT, "unit.renamed"):
            with self.subTest(value=value), self.assertNoLogs("app.access"):
                with self.assertRaises(TypeError) as caught:
                    async with audited(self.database, identity(ANA), value, NORTE):
                        self.fail("a operação não poderia começar")
                self.assertNotIn(value, "".join(traceback.format_exception(caught.exception)))
                with self.assertRaises(TypeError):
                    async with company_transaction(self.database, identity(ANA)) as operation:
                        await record(operation, value)
        self.assertEqual(self.query(EVENTS), [])

    async def test_nobody_changes_or_erases_it(self):
        await self.rename(identity(ANA))
        before = self.query(EVENTS)
        for statement in (
            "UPDATE audit_events SET outcome = 'denied'",
            "DELETE FROM audit_events",
            "TRUNCATE audit_events",
        ):
            for database in (self.database, self.open(MigrationDatabase)):
                with self.subTest(statement=statement), self.assertRaises(DatabaseFailure):
                    async with database.transaction() as session:
                        await session.execute(text(statement))
            with self.assertRaisesRegex(Exception, "só aceita acréscimos"):
                self.query(statement)  # nem o administrador, por engano
        self.assertEqual(self.query(EVENTS), before)


if __name__ == "__main__":
    unittest.main()
