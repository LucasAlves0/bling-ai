"""Versões das regras de negócio com PostgreSQL real: quem publica, a concorrência, o isolamento e o histórico."""

import asyncio
import unittest

import psycopg
import test_session_routes as route_tests
from access_support import ANA, BRUNO, DAVI, FABIO, HUGO, A, AccessTestCase, B, identity
from bling_support import text_result
from sqlalchemy import text
from test_bling_storage import RotatingBling

from app.access.permissions import AccessDenied
from app.access.team import TeamChanged
from app.business_rules import versions
from app.business_rules.policy import INITIAL, Policy
from app.config import AdminDatabase
from app.database.errors import DatabaseFailure

BROAD = Policy.model_validate({"incluidas": [{"nome": "Atendido"}, {"nome": "Em aberto"}]})
NARROW = Policy.model_validate({"incluidas": [{"nome": "Faturado"}], "abertas": [{"nome": "Em aberto"}]})


class RulesTestCase(AccessTestCase):
    async def read(self, actor=ANA, company=A) -> versions.Overview:
        return await versions.read_rules(self.database, identity(actor, company))

    async def save(self, policy=BROAD, seen=None, actor=ANA, company=A):
        return await versions.save_draft(self.database, identity(actor, company), seen, policy)

    async def publish(self, actor=ANA, company=A) -> None:
        found = await self.read(actor, company)
        await versions.publish(
            self.database, identity(actor, company), found.draft.id, found.draft.version, found.active.id
        )

    async def renew(self, policy, actor=ANA, company=A) -> None:
        await self.save(policy, None, actor, company)
        await self.publish(actor, company)

    async def refused(self, call, error=TeamChanged) -> None:
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(error):
            await call

    async def current(self, actor=ANA, company=A) -> versions.RulesVersion:
        return await versions.current_rules(self.database, identity(actor, company))


class VersionTests(RulesTestCase):
    async def test_the_initial_rule_applies_until_the_company_publishes(self):
        found = await self.read()
        self.assertEqual((found.active, found.draft, found.history), (versions.RulesVersion(INITIAL), None, ()))
        await self.save()
        self.assertEqual((await self.current()).policy, INITIAL)  # um rascunho não vale para nada
        await self.publish()
        now = await self.current()
        self.assertEqual((now.number, now.policy), (1, BROAD))
        self.assertEqual((await self.read()).active.published_by, "Ana Exemplo")
        self.assertEqual((await self.current(DAVI, B)).number, 0)  # a outra empresa não muda

    async def test_history_only_grows_and_going_back_is_another_version(self):
        for policy in (BROAD, NARROW):
            await self.renew(policy)
        first = (await self.read()).history[0]
        await versions.restore(self.database, identity(ANA), None, first.id)
        await self.publish()
        found = await self.read()
        self.assertEqual((found.active.number, found.active.policy, found.active.restored_from), (3, BROAD, 1))
        self.assertEqual([(old.number, old.policy) for old in found.history], [(2, NARROW), (1, BROAD)])
        self.assertEqual(found.history[0].ended_at, found.active.published_at)  # sem intervalo nem sobreposição
        self.assertEqual(
            self.query("SELECT action, outcome, count(*) FROM audit_events GROUP BY 1, 2 ORDER BY 1"),
            [("business_rules.published", "succeeded", 3), ("business_rules.saved", "succeeded", 3)],
        )

    async def test_a_published_version_never_changes(self):
        await self.renew(BROAD)
        await self.renew(NARROW)
        for change in (
            "UPDATE business_rules SET content = '{}' WHERE number = 1",
            "UPDATE business_rules SET content = '{}' WHERE number = 2",
            "UPDATE business_rules SET ended_at = NULL WHERE number = 1",
            "UPDATE business_rules SET ended_at = now() WHERE number = 1",
            "UPDATE business_rules SET number = 9 WHERE number = 2",
            "DELETE FROM business_rules WHERE number = 1",
        ):
            with (
                self.subTest(change=change),
                psycopg.connect(**self.settings(AdminDatabase).connection("mudanca")) as connection,
                self.assertRaises(psycopg.errors.ObjectNotInPrerequisiteState),
            ):
                connection.execute(change)

    async def test_the_api_only_reads_the_table(self):
        await self.save()
        for change in (
            "UPDATE business_rules SET number = 1",
            "DELETE FROM business_rules",
            "INSERT INTO business_rules (content) VALUES ('{}')",
        ):
            with self.subTest(change=change), self.assertRaises(DatabaseFailure):
                async with self.raw(ANA, A) as session:
                    await session.execute(text(change))


class WhoMayTests(RulesTestCase):
    async def test_only_the_owner_changes_and_only_the_own_company(self):
        draft = await self.save()
        seen = (await self.read()).draft.version
        for actor, company in ((HUGO, A), (BRUNO, A), (FABIO, A), (DAVI, A)):
            who = identity(actor, company)
            with self.subTest(actor=actor):
                for call in (
                    versions.save_draft(self.database, who, seen, NARROW),
                    versions.discard(self.database, who, draft, seen),
                    versions.publish(self.database, who, draft, seen, None),
                    versions.restore(self.database, who, seen, draft),
                ):
                    await self.refused(call, AccessDenied)
        # O proprietário de outra empresa: para ele, este rascunho não existe.
        await self.refused(versions.publish(self.database, identity(DAVI, B), draft, seen, None))
        await self.refused(versions.discard(self.database, identity(DAVI, B), draft, seen))
        await self.publish()
        mine = (await self.current()).id
        await self.refused(versions.restore(self.database, identity(DAVI, B), None, mine), AccessDenied)
        self.assertEqual((await self.read(DAVI, B)).history, ())

    async def test_who_sees_the_rules(self):
        await self.save()
        self.assertIsNotNone((await self.read(HUGO)).draft)
        self.assertFalse((await self.read(HUGO)).may_change)
        with self.assertRaises(AccessDenied):
            await self.read(FABIO)
        await self.publish()
        await self.save(NARROW)
        # A regra em vigor vale para quem consultar um total; o rascunho, o banco só mostra a quem administra.
        self.assertEqual((await self.current(FABIO)).number, 1)
        count = "SELECT count(*) FROM business_rules"
        for actor, company, seen in ((HUGO, A, 2), (BRUNO, A, 1), (FABIO, A, 1), (DAVI, B, 0), (DAVI, A, 0)):
            async with self.raw(actor, company) as session:
                with self.subTest(actor=actor, company=company):
                    self.assertEqual(await session.scalar(text(count)), seen)


class ConcurrencyTests(RulesTestCase):
    async def test_two_owners_do_not_overwrite_each_other(self):
        self.query("UPDATE company_memberships SET role = 'owner' WHERE user_id = %s AND company_id = %s", HUGO, A)
        with self.assertLogs("app.access", "WARNING"):
            outcomes = await asyncio.gather(self.save(), self.save(NARROW, actor=HUGO), return_exceptions=True)
        self.assertEqual(sorted(type(outcome).__name__ for outcome in outcomes), ["TeamChanged", "UUID"])
        self.assertEqual(self.value("SELECT count(*) FROM business_rules"), 1)
        draft = (await self.read()).draft
        await self.save(NARROW, draft.version)
        await self.refused(self.save(BROAD, draft.version))  # a página mostrava o de antes
        await self.refused(versions.discard(self.database, identity(ANA), draft.id, draft.version))

    async def test_publishing_twice_at_once_publishes_once(self):
        await self.save()
        found = (await self.read()).draft
        with self.assertLogs("app.access", "WARNING"):
            outcomes = await asyncio.gather(
                *(versions.publish(self.database, identity(ANA), found.id, found.version, None) for _ in range(4)),
                return_exceptions=True,
            )
        self.assertEqual(outcomes.count(None), 1)
        self.assertEqual(self.query("SELECT number FROM business_rules"), [(1,)])

    async def test_the_decision_was_about_the_version_on_the_screen(self):
        await self.renew(BROAD)
        old = (await self.current()).id
        await self.renew(NARROW)
        await self.save(BROAD)
        draft = (await self.read()).draft
        await self.refused(versions.publish(self.database, identity(ANA), draft.id, draft.version, old))
        self.assertEqual((await self.current()).number, 2)

    async def test_an_invalid_rule_does_not_take_the_place_of_the_good_one(self):
        await self.renew(BROAD)
        self.query(
            "INSERT INTO business_rules (company_id, content, edited_by, updated_at) "
            "VALUES (%s, '{\"incluidas\": []}', %s, now())",
            A,
            ANA,
        )
        self.assertEqual((await self.current()).policy, BROAD)
        with self.assertRaises(versions.RulesUnreadable):
            await self.read()


class RulesRouteTests(route_tests.SessionRouteTestCase):
    """Pelas rotas, com a sessão e o SDK reais e o Bling simulado."""

    _owner = route_tests.ConnectionOwnerTests
    address, answer, task, connect = _owner.address, _owner.answer, _owner.task, _owner.connect
    PERIOD = {"data_inicial": "2026-12-01", "data_final": "2026-12-07"}

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.fake = RotatingBling()
        self.fake.results = {
            "listStatusModules": text_result({"data": [{"id": 1, "nome": "Vendas", "descricao": ""}]}),
            "listStatusModuleTransitions": text_result(
                {
                    "data": [
                        {
                            "situacaoOrigem": {"id": 9, "nome": "Atendido"},
                            "situacaoDestino": {"id": 6, "nome": "Em aberto"},
                        }
                    ]
                }
            ),
        }
        orders = [
            {"id": n, "numero": n, "data": "2026-12-02", "total": total, "situacao": {"id": status}}
            for n, total, status in ((1, 10.1, 9), (2, 0.2, 6))
        ]
        self.fake.result = text_result({"_meta": {"has_more": False}, "data": orders})
        self.connections.transport = self.fake.transport()
        self.ana = await self.signed_in(ANA)
        await self.connect(self.ana)

    async def body(self, answer, status=200) -> dict:
        self.assertEqual(answer.status_code, status, answer.text)
        return answer.json()

    async def total(self) -> dict:
        address = "/pedidos/vendas/total?data_inicial=2026-12-01&data_final=2026-12-07"
        return await self.body(await self.ana.get(address))

    async def test_from_the_draft_to_the_total_and_back(self):
        self.assertEqual(((await self.total())["valor"], (await self.total())["regra"]["versao"]), ("10.10", 0))
        rule = BROAD.model_dump(mode="json")
        await self.body(await self.ana.post("/regras/rascunho", versao=None, regra=rule))
        simulated = await self.body(await self.ana.post("/regras/rascunho/simulacao", **self.PERIOD))
        self.assertEqual((simulated["atual"]["valor"], simulated["rascunho"]["valor"]), ("10.10", "10.30"))
        self.assertEqual((await self.total())["valor"], "10.10")
        page = await self.body(await self.ana.get("/regras"))
        draft = {"id": page["rascunho"]["id"], "versao": page["rascunho"]["versao"], "ativa": page["ativa"]["id"]}
        await self.body(await self.ana.post("/regras/rascunho/publicacao", **draft))
        total = await self.total()
        self.assertEqual((total["valor"], total["regra"]["versao"]), ("10.30", 1))
        self.refused(await self.ana.post("/regras/rascunho/publicacao", **draft), 409, "nao_se_aplica")
        hugo = await self.signed_in(HUGO)
        page = await self.body(await hugo.get("/regras"))
        self.assertEqual((page["pode_alterar"], page["ativa"]["publicada_por"]), (False, "Ana Exemplo"))
        self.refused(await hugo.post("/regras/rascunho", versao=None, regra=rule), 403, "sem_permissao")
        self.refused(await (await self.signed_in(BRUNO)).get("/regras"), 403, "sem_permissao")

    async def test_a_rule_the_account_does_not_know_stays_a_draft(self):
        await self.body(await self.ana.post("/regras/rascunho", versao=None, regra=NARROW.model_dump(mode="json")))
        page = await self.body(await self.ana.get("/regras"))
        draft = {"id": page["rascunho"]["id"], "versao": page["rascunho"]["versao"], "ativa": None}
        answer = self.refused(await self.ana.post("/regras/rascunho/publicacao", **draft), 422, "corrigir")
        self.assertIn("“Faturado” não existe", answer["detail"])
        self.assertEqual((await self.total())["regra"]["versao"], 0)
        body = {"versao": page["rascunho"]["versao"], "regra": {"incluidas": []}}
        await self.body(await self.ana.post("/regras/rascunho", **body), 422)


if __name__ == "__main__":
    unittest.main()
