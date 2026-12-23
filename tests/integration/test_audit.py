"""A trilha administrativa: o que é registrado, quem lê e o que não pode mudar."""

import asyncio
import unittest

from access_support import ANA, AURORA, BRUNO, CARLA, DAVI, FABIO, HUGO, A, AccessTestCase, B, identity, unit
from sqlalchemy import insert, select, text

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


class AuditTests(AccessTestCase):
    async def rename(self, who, name: str = "Norte 2") -> None:
        async with audited(self.database, who, "unit.renamed", "unit", NORTE, unit_id=NORTE) as operation:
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
        common = NORTE, "unit.renamed", NORTE
        self.assertEqual(
            self.query(f"{EVENTS} ORDER BY id"),
            [
                (who.user_id, A, *common, outcome, who.correlation_id, "bling_ai_api")
                for who, outcome in ((ana, "succeeded"), (bruno, "denied"), (ana, "failed"))
            ],
        )
        self.assertIn(str(bruno.correlation_id), "".join(logs.output))

    async def test_action_and_record_are_confirmed_together(self):
        with self.assertRaises(ValueError):
            async with company_transaction(self.database, identity(ANA)) as operation:
                await record(operation, "unit.renamed", "unit", NORTE)
                raise ValueError
        self.assertEqual(self.query(EVENTS), [])

    async def test_cancelled_operation_leaves_nothing(self):
        async def interrupted() -> None:
            async with audited(self.database, identity(ANA), "unit.created", "unit") as operation:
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
                await record(operation, "session.reviewed", "session")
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
        # Nomes fixos, e não frases: um e-mail ou uma senha não cabem no formato.
        for change in ({"action": "ana@demo.example entrou"}, {"resource_type": "Senha 123"}, {"outcome": "talvez"}):
            with self.subTest(change=change), self.assertRaises(DatabaseFailure) as caught:
                async with self.raw(ANA, A) as session:
                    await session.execute(insert(AuditEvent).inline().values(values | change))
            self.assertEqual(caught.exception.sqlstate, "23514")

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
