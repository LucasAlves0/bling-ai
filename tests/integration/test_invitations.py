"""Emitir, cancelar, reemitir e consultar convites, com a autoridade de quem convida."""

import asyncio
import unittest
from datetime import UTC, datetime, timedelta

from access_support import ANA, AURORA, BRUNO, CARLA, DAVI, FABIO, GABI, HUGO, REPARO, A, B, identity, unit
from invitation_support import DAY, NORTE, InvitationTestCase
from sqlalchemy import func, insert, select, update

from app.access import invitations
from app.access.accounts import InvalidEmail
from app.access.invitations import InvitationRefused, State
from app.access.permissions import AccessDenied, Role
from app.access.units import UnitRefused, create_unit
from app.database.errors import DatabaseFailure
from app.database.models import Invitation, InvitationUnit

IARA = "iara@demo.example"


class IssueTests(InvitationTestCase):
    async def test_authorized_invitation(self):
        before = datetime.now(UTC)
        issued = await self.issue("  Iara@Demo.example ", Role.MANAGER, ["norte", "Centro"], actor=HUGO)
        row = self.query("SELECT company_id, email, role, invited_by, status, replaces_id FROM invitations")
        self.assertEqual(row, [(A, IARA, "manager", HUGO, "pending", None)])
        self.assertAlmostEqual(issued.expires_at, before + DAY, delta=timedelta(seconds=30))
        self.assertEqual(self.value("SELECT count(*) FROM invitation_units WHERE company_id = %s", A), 2)
        self.assertEqual(self.events(issued.id), [("invitation.issued", "succeeded", HUGO)])
        # Convidar não cria pessoa nem vínculo.
        self.assertIsNone(self.person(IARA))

    async def test_only_the_hash_of_the_link_is_stored(self):
        issued = await self.issue(IARA)
        stored = self.value("SELECT encode(token_hash, 'hex') FROM outgoing_emails")
        self.assertEqual(stored, invitations.hash_token(issued.token).hex())
        found = "SELECT count(*) FROM (SELECT e::text AS t FROM outgoing_emails e UNION ALL SELECT i::text FROM "
        found += "invitations i UNION ALL SELECT j::text FROM fila.procrastinate_jobs j) AS r WHERE t LIKE %s"
        self.assertEqual(self.value(found, f"%{issued.token}%"), 0)

    async def test_who_invites_whom_follows_the_matrix(self):
        allowed = {ANA: set(Role), HUGO: {Role.MANAGER, Role.SELLER}, BRUNO: set(), FABIO: set()}
        for actor, roles in allowed.items():
            for role in Role:
                email = f"{role}-{str(actor)[:8]}@demo.example"
                with self.subTest(actor=actor, role=role):
                    if role in roles:
                        self.assertEqual(self.status(await self.issue(email, role, actor=actor)), "pending")
                        continue
                    with self.assertLogs("app.access", "WARNING") as logs, self.assertRaises(AccessDenied):
                        await self.issue(email, role, actor=actor)
                    self.assertNotIn(email, "".join(logs.output))
                    self.assertEqual(self.events()[-1], ("invitation.issued", "denied", actor))
        self.assertEqual(self.value("SELECT count(*) FROM invitations"), 6)

    async def test_former_member_does_not_invite(self):
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(AccessDenied):
            await self.issue(IARA, actor=CARLA)

    async def test_units_must_be_active_and_from_the_company(self):
        self.query("UPDATE units SET deactivated_at = now() WHERE id = %s", NORTE)
        for role, units, reason in (
            (Role.SELLER, [], "pelo menos uma unidade"),
            (Role.MANAGER, [], "pelo menos uma unidade"),
            (Role.SELLER, ["Sul"], "não encontrada nesta empresa: Sul"),  # existe só na outra empresa
            (Role.SELLER, ["Norte"], "não encontrada"),  # desativada
        ):
            refused = self.assertRaisesRegex(InvitationRefused, reason)
            with self.subTest(units=units), self.assertLogs("app.access", "WARNING"), refused:
                await self.issue(IARA, role, units)
        await self.issue(IARA, Role.ADMIN, [])
        self.assertEqual(self.value("SELECT count(*) FROM invitations"), 1)

    async def test_member_is_not_invited_again(self):
        with self.assertLogs("app.access", "WARNING"), self.assertRaisesRegex(InvitationRefused, "já participa"):
            await self.issue("bruno@demo.example")
        # Participar de outra empresa não é assunto de quem convida: nada é recusado nem avisado.
        await self.issue("davi@demo.example")

    async def test_administrator_does_not_reach_an_owner_or_former_administrator(self):
        former = self.new_person("Iara")
        self.join(former, A, "admin")
        self.query("UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s", former)
        for email in ("ana@demo.example", IARA):
            with self.subTest(email=email), self.assertLogs("app.access", "WARNING"), self.assertRaises(AccessDenied):
                await self.issue(email, actor=HUGO)
        await self.issue(IARA, actor=ANA)

    async def test_invalid_email_is_not_repeated(self):
        for email in ("sem-arroba", "a b@demo.example", "x@"):
            with self.assertRaises(InvalidEmail) as caught:
                await self.issue(email)
            self.assertNotIn(email, str(caught.exception))

    async def test_one_pending_per_person_and_company(self):
        first = await self.issue(IARA)
        with self.assertLogs("app.access", "WARNING"), self.assertRaisesRegex(InvitationRefused, "Já existe"):
            await self.issue(IARA)
        await self.issue(IARA, units=["Sul"], actor=DAVI, company=B)  # outra empresa não interfere
        self.expire(first)
        second = await self.issue(IARA)
        self.assertEqual((self.status(first), self.status(second)), ("expired", "pending"))

    async def test_two_people_inviting_at_once(self):
        with self.assertLogs("app.access", "WARNING"):
            results = await asyncio.gather(
                self.issue(IARA, actor=ANA), self.issue(IARA, actor=HUGO), return_exceptions=True
            )
        self.assertEqual(sum(isinstance(result, InvitationRefused) for result in results), 1)
        self.assertEqual(self.value("SELECT count(*) FROM invitations WHERE status = 'pending'"), 1)


class CloseTests(InvitationTestCase):
    async def test_cancel(self):
        issued = await self.issue(IARA)
        await invitations.cancel(self.database, identity(HUGO), IARA)
        self.assertEqual(self.status(issued), "cancelled")
        self.assertEqual(self.events(issued.id)[-1], ("invitation.cancelled", "succeeded", HUGO))
        self.assertEqual((await invitations.preview(self.database, issued.token)).state, State.CANCELLED)
        with self.assertLogs("app.access", "WARNING"), self.assertRaisesRegex(InvitationRefused, "pendente"):
            await invitations.cancel(self.database, identity(HUGO), IARA)

    async def test_reissue_replaces_the_link_and_keeps_the_offer(self):
        first = await self.issue(IARA, Role.MANAGER, ["Norte", "Centro"])
        second = await self.mailed(await invitations.reissue(self.database, identity(HUGO), IARA, DAY))
        self.assertEqual((self.status(first), self.status(second)), ("replaced", "pending"))
        self.assertEqual(self.value("SELECT replaces_id FROM invitations WHERE id = %s", second.id), first.id)
        self.assertEqual(self.events(second.id), [("invitation.reissued", "succeeded", HUGO)])
        self.assertEqual((await invitations.preview(self.database, first.token)).state, State.CANCELLED)
        offer = await invitations.preview(self.database, second.token)
        self.assertEqual((offer.role, offer.units), (Role.MANAGER, ("Centro", "Norte")))
        self.query("UPDATE units SET deactivated_at = now() WHERE id = %s", NORTE)
        with self.assertLogs("app.access", "WARNING"), self.assertRaisesRegex(InvitationRefused, "Norte"):
            await invitations.reissue(self.database, identity(ANA), IARA, DAY)
        self.assertEqual(self.status(second), "pending")  # a recusa não encerra o que valia

    async def test_reissue_checks_the_person_again(self):
        """Quem entrou por outro caminho, ou subiu de perfil, não recebe um link que não serviria."""
        first = await self.issue("gabi@demo.example", Role.MANAGER, ["Sul"], actor=DAVI, company=B)
        self.give_password(GABI)
        with self.assertLogs("app.access", "WARNING"), self.assertRaisesRegex(InvitationRefused, "já participa"):
            await invitations.reissue(self.database, identity(DAVI, B), "gabi@demo.example", DAY)
        self.assertEqual(self.status(first), "pending")
        self.query("UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s", BRUNO)
        await self.issue("bruno@demo.example", actor=HUGO)
        self.query("UPDATE company_memberships SET role = 'admin' WHERE user_id = %s", BRUNO)
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(AccessDenied):
            await invitations.reissue(self.database, identity(HUGO), "bruno@demo.example", DAY)

    async def test_who_does_not_manage_cannot_close(self):
        issued = await self.issue(IARA, Role.ADMIN, [])
        for actor, error in ((BRUNO, AccessDenied), (FABIO, AccessDenied), (HUGO, InvitationRefused)):
            for operation in (
                invitations.cancel(self.database, identity(actor), IARA),
                invitations.reissue(self.database, identity(actor), IARA, DAY),
            ):
                with self.subTest(actor=actor), self.assertLogs("app.access", "WARNING"), self.assertRaises(error):
                    await operation
        self.assertEqual(self.status(issued), "pending")

    async def test_pending_list_shows_only_what_the_person_manages(self):
        await self.issue(IARA, Role.ADMIN, [])
        seller = await self.issue("joao@demo.example", Role.SELLER, ["Norte", "Centro"])
        await self.issue("lia@demo.example", units=["Sul"], actor=DAVI, company=B)
        self.expire(seller)
        rows = await invitations.list_pending(self.database, identity(HUGO))
        self.assertEqual(
            [(row.email, row.role, row.units, row.state) for row in rows],
            [("joao@demo.example", "seller", "Centro, Norte", "expired")],
        )
        self.assertEqual(len(await invitations.list_pending(self.database, identity(ANA))), 2)
        with self.assertRaises(AccessDenied):
            await invitations.list_pending(self.database, identity(BRUNO))


class DatabaseRulesTests(InvitationTestCase):
    """As mesmas recusas, sem o código no caminho."""

    async def refused(self, actor, company, statement) -> None:
        with self.assertRaises(DatabaseFailure) as caught:
            async with self.raw(actor, company) as session:
                await session.execute(statement)
        self.assertEqual(caught.exception.sqlstate, "42501")

    def values(self, **changes) -> dict:
        expires_at = datetime.now(UTC) + DAY
        base = {"company_id": A, "email": IARA, "role": "seller", "invited_by": HUGO}
        return {**base, "expires_at": expires_at, **changes}

    async def test_nobody_invites_as_someone_else_or_for_another_company(self):
        for changes in (
            {"role": "admin"},
            {"invited_by": ANA},
            {"company_id": B},
            {"invited_by": None, "role": "owner"},
        ):
            with self.subTest(changes=changes):
                await self.refused(HUGO, A, insert(Invitation).inline().values(**self.values(**changes)))

    async def test_unit_of_another_company_or_inactive(self):
        issued = await self.issue(IARA, actor=HUGO)
        self.query("UPDATE units SET deactivated_at = now() WHERE name = 'Centro'")
        for company, place in ((A, unit(REPARO, "Sul")), (B, unit(REPARO, "Sul")), (A, unit(AURORA, "Centro"))):
            values = {"invitation_id": issued.id, "unit_id": place, "company_id": company}
            with self.subTest(place=place):
                await self.refused(HUGO, A, insert(InvitationUnit).inline().values(values))

    async def test_closed_invitation_does_not_reopen_and_is_never_accepted_by_hand(self):
        issued = await self.issue(IARA, actor=HUGO)
        await self.refused(HUGO, A, update(Invitation).values(status="accepted", closed_at=datetime.now(UTC)))
        await invitations.cancel(self.database, identity(HUGO), IARA)
        async with self.raw(ANA, A) as session:
            again = await session.execute(update(Invitation).values(status="replaced"))
            self.assertEqual(again.rowcount, 0)
        self.assertEqual(self.status(issued), "cancelled")

    async def test_other_company_sees_nothing(self):
        await self.issue(IARA)
        for actor, company in ((DAVI, B), (BRUNO, A), (FABIO, A), (ANA, None), (None, A)):
            async with self.raw(actor, company) as session:
                self.assertEqual((await session.scalars(select(Invitation.id))).all(), [])
                self.assertEqual((await session.scalars(select(InvitationUnit.unit_id))).all(), [])

    async def test_participation_is_only_told_to_who_manages_people(self):
        question = select(func.already_participates("bruno@demo.example"))
        for actor, company, answer in ((ANA, A, True), (HUGO, A, True), (FABIO, A, False), (DAVI, B, False)):
            async with self.raw(actor, company) as session:
                self.assertEqual(await session.scalar(question), answer)
        async with self.raw(None, None) as session:
            self.assertFalse(await session.scalar(question))


class UnitTests(InvitationTestCase):
    async def test_only_the_owner_creates_units(self):
        created = await create_unit(self.database, identity(ANA), "  Loja Sul ")
        self.assertEqual(self.value("SELECT name FROM units WHERE id = %s", created), "Loja Sul")
        self.assertEqual(self.events(created), [("unit.created", "succeeded", ANA)])
        for actor in (HUGO, BRUNO, FABIO):
            with self.subTest(actor=actor), self.assertLogs("app.access", "WARNING"), self.assertRaises(AccessDenied):
                await create_unit(self.database, identity(actor), "Não autorizada")
        self.assertEqual(self.events()[-1], ("unit.created", "denied", FABIO))

    async def test_invalid_or_repeated_name(self):
        for name in ("  ", "x" * 121, "Loja\x00"):
            with self.subTest(name=name), self.assertRaisesRegex(UnitRefused, "1 a 120"):
                await create_unit(self.database, identity(ANA), name)
        with self.assertLogs("app.access", "WARNING"), self.assertRaisesRegex(UnitRefused, "Já existe"):
            await create_unit(self.database, identity(ANA), "NORTE")


if __name__ == "__main__":
    unittest.main()
