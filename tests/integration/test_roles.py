"""O banco aplica as mesmas regras de perfil que o código, mesmo sem o código no caminho."""

import asyncio
import itertools
import unittest
from datetime import UTC, datetime, timedelta

from access_support import ANA, BRUNO, DAVI, FABIO, HUGO, A, AccessTestCase, B, identity
from sqlalchemy import func, insert, update
from sqlalchemy.exc import DBAPIError

from app.access.context import company_transaction
from app.access.permissions import Access, Permission, Role
from app.database.errors import DatabaseFailure
from app.database.models import CompanyMembership, Invitation

ACTORS = {Role.OWNER: ANA, Role.ADMIN: HUGO, Role.MANAGER: BRUNO, Role.SELLER: FABIO}


def change(user):
    return update(CompanyMembership).where(CompanyMembership.user_id == user)


class HierarchyTests(AccessTestCase):
    async def accepted(self, session, statement) -> bool:
        """Tenta e desfaz, para cada caso partir do mesmo estado."""
        point = await session.begin_nested()
        try:
            return (await session.execute(statement)).rowcount != 0  # zero: a linha não está ao alcance
        except DBAPIError as exc:
            self.assertEqual(exc.orig.sqlstate, "42501")
            return False
        finally:
            await point.rollback()

    async def test_database_and_code_agree_on_who_manages_whom(self):
        """Se alguém mudar só um dos lados, a diferença aparece aqui."""
        targets = {role: self.new_person(f"alvo_{role}") for role in Role}
        tomorrow = datetime.now(UTC) + timedelta(days=1)
        for role, user in targets.items():
            self.join(user, A, role)
        for actor_role, actor in ACTORS.items():
            access = Access(actor, A, actor_role)
            async with self.raw(actor, A) as session:
                for role in Role:
                    values = {"email": "novata@demo.example", "token_hash": b"0" * 32, "expires_at": tomorrow}
                    invitation = insert(Invitation).inline().values(company_id=A, invited_by=actor, role=role, **values)
                    with self.subTest(actor=actor_role, invites=role):
                        self.assertEqual(await self.accepted(session, invitation), access.manages(role))
                for before, after in itertools.product(Role, repeat=2):
                    with self.subTest(actor=actor_role, before=before, after=after):
                        self.assertEqual(
                            await self.accepted(session, change(targets[before]).values(role=after)),
                            access.manages(before) and access.manages(after),
                        )

    async def test_nobody_promotes_themselves(self):
        for actor in (HUGO, BRUNO, FABIO):
            async with self.raw(actor, A) as session:
                self.assertFalse(await self.accepted(session, change(actor).values(role="owner")))

    async def test_extra_permissions_are_granted_only_by_who_may(self):
        cases = (("can_view_costs", Permission.VIEW_COSTS), ("can_curate", Permission.CURATE))
        for curator in (False, True):
            self.query("UPDATE company_memberships SET can_curate = %s WHERE user_id = %s", curator, HUGO)
            extras = frozenset({Permission.CURATE} if curator else ())
            for access in (Access(ANA, A, Role.OWNER), Access(HUGO, A, Role.ADMIN, extras=extras)):
                async with self.raw(access.user_id, A) as session:
                    for column, permission in cases:
                        with self.subTest(actor=access.role, permission=permission, curator=curator):
                            self.assertEqual(
                                await self.accepted(session, change(BRUNO).values({column: True})),
                                access.may_grant(permission),
                            )

    async def test_administrator_may_keep_or_remove_what_the_owner_granted(self):
        self.query("UPDATE company_memberships SET can_view_costs = true WHERE user_id = %s", BRUNO)
        async with self.raw(HUGO, A) as session:
            self.assertTrue(await self.accepted(session, change(BRUNO).values(can_curate=False)))
            self.assertTrue(await self.accepted(session, change(BRUNO).values(can_view_costs=False)))

    async def test_extra_permissions_do_not_come_back_with_the_person(self):
        self.query("UPDATE company_memberships SET can_view_costs = true WHERE user_id = %s", BRUNO)
        leave = change(BRUNO).values(deactivated_at=func.now())
        with self.assertRaises(DatabaseFailure) as caught:
            async with company_transaction(self.database, identity(HUGO)) as operation:
                await operation.session.execute(leave)
        self.assertEqual(caught.exception.constraint, "ck_company_memberships_costs_allowed")
        async with company_transaction(self.database, identity(HUGO)) as operation:
            await operation.session.execute(leave.values(can_view_costs=False))
        # Voltar é só por um novo convite: o vínculo desativado saiu do alcance da API (DT-34).
        for actor in (HUGO, ANA):
            async with company_transaction(self.database, identity(actor)) as operation:
                back = await operation.session.execute(change(BRUNO).values(deactivated_at=None))
                self.assertEqual(back.rowcount, 0)

    async def test_seller_never_sees_costs(self):
        with self.assertRaises(DatabaseFailure) as caught:
            async with company_transaction(self.database, identity(ANA)) as operation:
                await operation.session.execute(change(FABIO).values(can_view_costs=True))
        self.assertEqual(caught.exception.constraint, "ck_company_memberships_costs_allowed")


class LastOwnerTests(AccessTestCase):
    async def refused(self, statement) -> None:
        with self.assertRaises(DatabaseFailure) as caught:
            async with company_transaction(self.database, identity(ANA)) as operation:
                await operation.session.execute(statement)
        self.assertEqual(caught.exception.constraint, "company_keeps_an_owner")

    def owners(self) -> int:
        return self.value("SELECT count(*) FROM company_memberships WHERE role = 'owner' AND company_id = %s", A)

    async def test_last_owner_cannot_leave(self):
        await self.refused(change(ANA).values(role="admin"))
        await self.refused(change(ANA).values(deactivated_at=func.now()))
        # Vale também para quem administra o banco: por engano, a empresa ficaria sem ninguém.
        for statement in (
            "UPDATE users SET deactivated_at = now() WHERE id = %s",
            "DELETE FROM company_memberships WHERE user_id = %s",
        ):
            self.query("DELETE FROM unit_memberships WHERE user_id = %s", DAVI)
            with self.subTest(statement=statement), self.assertRaisesRegex(Exception, "sem proprietário"):
                self.query(statement, DAVI)

    async def test_owner_leaves_when_another_active_one_stays(self):
        other = self.new_person("Iara")
        self.join(other, A, "owner")
        self.query("UPDATE users SET deactivated_at = now() WHERE id = %s", other)
        await self.refused(change(ANA).values(role="admin"))  # a outra pessoa não está ativa
        self.query("UPDATE users SET deactivated_at = NULL WHERE id = %s", other)
        async with company_transaction(self.database, identity(ANA)) as operation:
            await operation.session.execute(change(ANA).values(role="admin"))
        self.assertEqual(self.owners(), 1)

    async def test_two_owners_leaving_at_the_same_time(self):
        other = self.new_person("Iara")
        self.join(other, A, "owner")
        ready = asyncio.Barrier(2)

        async def leave(user) -> None:
            async with company_transaction(self.database, identity(user)) as operation:
                await ready.wait()  # as duas já leram que existem duas proprietárias
                await operation.session.execute(change(user).values(role="admin"))
                await asyncio.sleep(0.2)

        results = await asyncio.gather(leave(ANA), leave(other), return_exceptions=True)
        failures = [result for result in results if result is not None]
        self.assertEqual([failure.constraint for failure in failures], ["company_keeps_an_owner"])
        self.assertEqual(self.owners(), 1)

    async def test_companies_do_not_affect_each_other(self):
        self.join(ANA, B, "owner")
        self.query("UPDATE company_memberships SET role = 'admin' WHERE user_id = %s AND company_id = %s", ANA, B)
        await self.refused(change(ANA).values(role="admin"))


if __name__ == "__main__":
    unittest.main()
