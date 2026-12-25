"""As regras de sugestão pelas rotas, com o banco real: quem escreve, publica, pausa, e o que nunca muda."""

import asyncio
import unittest
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import psycopg
import test_session_routes  # pelo módulo: importar a classe repetiria os testes dela
from access_support import BRUNO, DAVI, HUGO
from app_support import app
from product_support import SimulatedProducts
from session_support import ANA, FABIO, A, B
from test_bling_journey import TwoAccounts
from test_links import NORTE, SUL
from test_session_routes import Browser, SessionRouteTestCase

from app.access.context import SERVICE, Identity, service_transaction
from app.config import WorkerDatabase
from app.offers import rules
from app.offers.engine import Reason, Rule

RULES = "/sugestoes/regras"
DRAFT = {
    "titulo": "Borracha com a de freezer",
    "produto_x": "1",
    "produto_y": "2",
    "compatibilidade": "confirmed",
    "evidencia": "Conferido pela equipe fictícia no catálogo de teste.",
}


class OfferRuleTestCase(SessionRouteTestCase):
    """As duas empresas conectadas de verdade ao Bling simulado. Só o catálogo de produtos é inventado."""

    _owner = test_session_routes.ConnectionOwnerTests
    address, answer, task = _owner.address, _owner.answer, _owner.task

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.fake = TwoAccounts()
        self.connections.transport = self.fake.transport()
        self.products = SimulatedProducts()
        changed = patch.object(app.state, "product_source", self.products)
        changed.start()
        self.addCleanup(changed.stop)
        self.worker = self.open(WorkerDatabase)
        for person, company, account in ((ANA, A, 7), (DAVI, B, 9)):
            self.fake.next_account = account
            tab = await self.page(person, company)
            self.assertEqual((await tab.post("/auth/bling/connect")).status_code, 202)
            await self.answer(await self.address(tab))
            await self.task(company)

    async def page(self, person=ANA, company=A) -> Browser:
        return Browser(self.http, await self.enter(person, company))

    async def rules(self, tab) -> list[dict]:
        answer = await tab.get(RULES)
        self.assertEqual(answer.status_code, 200, answer.text)
        return answer.json()["regras"]

    async def done(self, answer) -> None:
        self.assertEqual((answer.status_code, answer.json()), (200, {"resultado": "feito"}))

    async def publish(self, tab, position=0):
        rule = (await self.rules(tab))[position]
        path = f"{RULES}/{rule['id']}/publicacao"
        return await tab.post(path, revisao=rule["revisao"], rascunho=rule["rascunho"]["id"])

    def trail(self, last: int) -> list[str]:
        found = self.query("SELECT action FROM audit_events WHERE company_id = %s ORDER BY id DESC LIMIT %s", A, last)
        return [action for (action,) in reversed(found)]

    async def published(self, tab, **changes) -> dict:
        await self.done(await tab.post(RULES, **(DRAFT | changes)))
        await self.done(await self.publish(tab))
        return (await self.rules(tab))[0]

    async def worker_sees(self, company=A) -> list[Rule]:
        return await rules.published_rules(self.worker, Identity(SERVICE, company), service_transaction)


class WritingTests(OfferRuleTestCase):
    async def test_from_draft_to_a_rule_that_holds_with_the_names_the_bling_gave(self):
        tab = await self.page()
        await self.done(await tab.post(RULES, **DRAFT, unidade=str(NORTE), prioridade=5, estoque_minimo="2.5"))
        rule = (await self.rules(tab))[0]
        draft = rule["rascunho"]
        self.assertEqual((rule["publicada"], rule["pausada"], draft["numero"]), (None, False, 1))
        self.assertEqual(
            draft["produto_x"], {"id": "1", "codigo": "0012", "descricao": "Borracha fictícia de geladeira"}
        )
        self.assertEqual((draft["unidade"]["nome"], draft["estoque_minimo"], draft["prioridade"]), ("Norte", "2.5", 5))
        self.assertEqual(await self.worker_sees(), [])  # um rascunho não vale para nada
        await self.done(await self.publish(tab))
        found = await self.worker_sees()
        self.assertEqual([(one.trigger, one.offer, one.unit, one.paused, one.holds) for one in found],
                         [("1", "2", NORTE, False, True)])  # fmt: skip
        self.assertEqual(self.trail(2), ["offer_rule.saved", "offer_rule.published"])

    async def test_editing_creates_another_version_and_the_old_one_never_changes(self):
        tab = await self.page()
        first = await self.published(tab)
        await self.done(
            await tab.post(RULES, **(DRAFT | {"titulo": "Outro nome"}), regra=first["id"], revisao=first["revisao"])
        )
        now = (await self.rules(tab))[0]
        self.assertEqual((now["publicada"]["titulo"], now["rascunho"]["numero"]), (DRAFT["titulo"], 2))
        await self.done(await self.publish(tab))
        history = (await tab.get(f"{RULES}/{first['id']}/versoes")).json()["versoes"]
        self.assertEqual([(one["numero"], one["terminou_em"] is None) for one in history], [(2, True), (1, False)])
        self.assertEqual(history[1]["publicada_por"], "Ana Exemplo")
        for change in ("title = 'X'", "min_stock = 9", "ended_at = NULL"):
            with self.assertRaises(psycopg.errors.RestrictViolation):
                self.query(f"UPDATE offer_rule_versions SET {change} WHERE number = 1")  # noqa: S608
        with self.assertRaises(psycopg.errors.RestrictViolation):
            self.query("DELETE FROM offer_rule_versions WHERE number = 1")

    async def test_products_are_looked_up_now_and_a_missing_one_is_never_replaced(self):
        tab = await self.page()
        for changes, status in (
            ({"produto_y": "77"}, 422),
            ({"produto_y": "3"}, 422),  # inativo
            ({"produto_y": "0012"}, 422),  # é um código, e não um ID
            ({"produto_y": "1"}, 422),
            ({"inicio": "2026-12-24T10:00:00Z", "fim": "2026-12-24T09:00:00Z"}, 422),
            ({"unidade": str(SUL)}, 403),  # de outra empresa
            ({"unidade": str(uuid.uuid4())}, 403),
        ):
            with self.subTest(changes=changes):
                self.assertEqual((await tab.post(RULES, **(DRAFT | changes))).status_code, status)
        self.assertEqual(await self.rules(tab), [])
        await self.done(await tab.post(RULES, **DRAFT))
        self.products.products.pop(1)  # retirado do Bling depois do rascunho
        answer = await self.publish(tab)
        self.assertEqual((answer.status_code, "não foi encontrado" in answer.json()["detail"]), (422, True))
        with patch.object(app.state, "product_source", None):
            view = (await tab.get(RULES)).json()
            self.assertEqual((view["produtos_disponiveis"], bool(view["motivo"])), (False, True))
            self.assertEqual((await tab.post(RULES, **DRAFT)).status_code, 503)

    async def test_nothing_is_published_without_proof_of_compatibility(self):
        tab = await self.page()
        for changes, said in (
            ({"compatibilidade": "unknown"}, "compatibilidade confirmada"),
            ({"compatibilidade": "incompatible"}, "compatibilidade confirmada"),
            ({"evidencia": "  "}, "evidência"),
            ({"fim": (datetime.now(UTC) - timedelta(minutes=1)).isoformat()}, "vigência já passou"),
        ):
            with self.subTest(changes=changes):
                await self.done(await tab.post(RULES, **(DRAFT | changes)))
                answer = await self.publish(tab)
                self.assertEqual(answer.status_code, 422, answer.text)
                self.assertIn(said, answer.json()["detail"])
        self.assertEqual(await self.worker_sees(), [])

    async def test_the_same_pair_in_the_same_place_is_published_once(self):
        tab = await self.page()
        await self.published(tab)
        await self.published(tab, unidade=str(NORTE))  # outro lugar
        await self.done(await tab.post(RULES, **DRAFT))
        answer = await self.publish(tab)
        self.assertEqual((answer.status_code, "mesmos produtos" in answer.json()["detail"]), (422, True))
        oldest = (await self.rules(tab))[-1]
        await self.done(await tab.post(f"{RULES}/{oldest['id']}/arquivamento", revisao=oldest["revisao"]))
        await self.done(await self.publish(tab))


class ChangingTests(OfferRuleTestCase):
    async def test_pausing_and_archiving_hold_at_once_and_an_old_screen_is_refused(self):
        tab = await self.page()
        rule = await self.published(tab)
        path, seen = f"{RULES}/{rule['id']}", rule["revisao"]
        await self.done(await tab.post(f"{path}/pausa", revisao=seen, pausada=True))
        self.assertEqual([one.paused for one in await self.worker_sees()], [True])
        for action, body in (("pausa", {"pausada": False}), ("arquivamento", {})):
            self.assertEqual((await tab.post(f"{path}/{action}", revisao=seen, **body)).status_code, 409)
        self.assertEqual((await tab.post(RULES, **DRAFT, regra=rule["id"], revisao=seen)).status_code, 409)
        await self.done(await tab.post(f"{path}/pausa", revisao=seen + 1, pausada=False))
        await self.done(await tab.post(f"{path}/arquivamento", revisao=seen + 2))
        self.assertEqual((await self.worker_sees(), await self.rules(tab)), ([], []))
        self.assertEqual((await tab.post(f"{path}/pausa", revisao=seen + 3, pausada=False)).status_code, 409)
        self.assertEqual(len((await tab.get(f"{path}/versoes")).json()["versoes"]), 1)

    async def test_two_people_at_once_and_only_one_change_stays(self):
        ana, hugo = await self.page(), await self.page(HUGO)
        self.query("UPDATE company_memberships SET can_curate = true WHERE user_id = %s", HUGO)
        rule = await self.published(ana)
        body = {"regra": rule["id"], "revisao": rule["revisao"]}
        answers = await asyncio.gather(
            ana.post(RULES, **(DRAFT | {"titulo": "Da Ana"}), **body),
            hugo.post(RULES, **(DRAFT | {"titulo": "Do Hugo"}), **body),
        )
        self.assertEqual(sorted(answer.status_code for answer in answers), [200, 409])
        said = ["Da Ana", "Do Hugo"][[answer.status_code for answer in answers].index(200)]
        self.assertEqual((await self.rules(ana))[0]["rascunho"]["titulo"], said)

    async def test_another_connection_asks_for_the_products_again(self):
        tab = await self.page()
        rule = await self.published(tab)
        await self.done(await tab.post(RULES, **DRAFT, regra=rule["id"], revisao=rule["revisao"]))
        self.query("UPDATE bling_connections SET generation = generation + 1 WHERE company_id = %s", A)
        self.assertEqual([one.holds for one in await self.worker_sees()], [False])
        now = (await self.rules(tab))[0]
        self.assertEqual((now["publicada"]["conexao_atual"], now["rascunho"]["conexao_atual"]), (False, False))


class AccessTests(OfferRuleTestCase):
    async def test_only_who_curates_and_only_in_the_own_company(self):
        ana = await self.page()
        rule = await self.published(ana)
        for person in (HUGO, BRUNO, FABIO):
            tab = await self.page(person)
            for answer in (
                await tab.get(RULES),
                await tab.post(RULES, **DRAFT),
                await tab.post(f"{RULES}/{rule['id']}/pausa", revisao=rule["revisao"], pausada=True),
                await tab.post(f"{RULES}/simulacao", itens=[]),
            ):
                self.assertEqual((answer.status_code, answer.json()["motivo"]), (403, "sem_permissao"))
        # A curadoria é liberada pessoa a pessoa, e vale para qualquer perfil.
        self.query("UPDATE company_memberships SET can_curate = true WHERE user_id = %s AND company_id = %s", FABIO, A)
        self.assertEqual(len(await self.rules(await self.page(FABIO))), 1)
        davi = await self.page(DAVI, B)
        self.assertEqual(await self.rules(davi), [])
        self.assertEqual((await davi.get(f"{RULES}/{rule['id']}/versoes")).json(), {"versoes": []})
        stolen = await davi.post(f"{RULES}/{rule['id']}/pausa", revisao=rule["revisao"], pausada=True)
        self.assertEqual(stolen.status_code, 409)  # como se não existisse
        self.assertEqual([one.paused for one in await self.worker_sees()], [False])
        self.assertEqual(await self.worker_sees(B), [])


class SimulationTests(OfferRuleTestCase):
    async def test_shows_the_reasons_and_the_choice_without_touching_anything(self):
        tab = await self.page()
        await self.published(tab, prioridade=60, titulo="Geral")
        await self.published(tab, prioridade=60, titulo="Do Norte", unidade=str(NORTE))
        await self.done(await tab.post(RULES, **(DRAFT | {"compatibilidade": "unknown", "titulo": "Sem prova"})))
        asked = len(self.products.asked)
        sale = {"itens": [{"produto": "1"}], "unidade": str(NORTE), "estoque": {"2": "3"}}
        view = (await tab.post(f"{RULES}/simulacao", **sale)).json()
        found = {one["titulo"]: one for one in view["avaliadas"]}
        self.assertEqual(view["escolhida"], found["Do Norte"]["versao"])
        self.assertEqual(found["Geral"]["recusada_por"], None)
        self.assertEqual((found["Sem prova"]["recusada_por"], found["Sem prova"]["rascunho"]),
                         (Reason.COMPATIBILITY, True))  # fmt: skip
        self.assertEqual(len(found["Geral"]["conferencias"]), len(Reason))
        for changes, reason in (
            ({"estoque": {}}, Reason.STOCK_UNKNOWN),
            ({"itens": [{"produto": "1"}, {"produto": "2"}]}, Reason.WITH_Y),
            ({"aberta": False}, Reason.NOT_OPEN),
        ):
            view = (await tab.post(f"{RULES}/simulacao", **(sale | changes))).json()
            self.assertEqual(view["escolhida"], None)
            self.assertEqual({one["recusada_por"] for one in view["avaliadas"] if not one["rascunho"]}, {reason})
        self.assertEqual(len(self.products.asked), asked)


if __name__ == "__main__":
    unittest.main()
