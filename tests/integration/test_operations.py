"""A Central de Operações pelas rotas, com o banco real: quem vê qual venda, e o que cada situação mostra."""

import unittest
import uuid

from access_support import BRUNO, DAVI, ELISA, HUGO
from pos_support import message
from sale_support import CANCELLED, DONE, OPEN, STRANGE, IntakeTestCase, sale
from session_support import ANA, FABIO, A, B
from sqlalchemy import text
from test_links import DEPOSITO, NORTE, SUL

OPERATIONS = "/operacoes"


class OperationsTestCase(IntakeTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.publish_rules()

    async def link_everything(self) -> None:
        """Loja 101 no Depósito, com Fábio (7); loja 102 no Norte, com Bruno (8)."""
        await self.store()
        await self.store("102", NORTE)
        await self.person()
        await self.person(BRUNO, "8")

    async def seen(self, person=ANA, company=A) -> dict:
        answer = await (await self.tab(person, company)).get(OPERATIONS)
        self.assertEqual(answer.status_code, 200, answer.text)
        return answer.json()

    async def numbers(self, person=ANA, company=A) -> list[str]:
        return sorted(one["numero"] for one in (await self.seen(person, company))["vendas"])

    async def sell(self, order: int, store="101", seller="7", status=OPEN, **changes) -> None:
        self.bling.put(sale(order, number=str(order), store=store, seller=seller, status=status, **changes))
        said = {"loja": store and {"id": int(store)}, "vendedor": seller and {"id": int(seller)}}
        await self.follow(f"ev-{order}", order, situacao={"id": int(status)}, **said)


class ScopeTests(OperationsTestCase):
    async def test_each_person_sees_only_what_they_reach(self):
        await self.link_everything()
        await self.sell(1)  # Fábio, no Depósito
        await self.sell(2, seller="8")  # Bruno, no Depósito
        await self.sell(3, store="102", seller="8")  # Bruno, no Norte
        await self.sell(4, store="102", seller="7")  # Fábio, em uma unidade que não é dele
        await self.sell(5, store="999")  # loja que ninguém ligou
        await self.sell(6, store=None)
        for person, expected in (
            (ANA, ["1", "2", "3", "4", "5", "6"]),
            (HUGO, ["1", "2", "3", "4", "5", "6"]),
            (BRUNO, ["3", "4"]),  # gerente do Norte: todos os vendedores de lá
            (FABIO, ["1"]),  # vendedor do Depósito: só as próprias
        ):
            with self.subTest(person=person):
                self.assertEqual(await self.numbers(person), expected)

    async def test_the_other_company_with_the_same_codes_sees_nothing_of_it(self):
        await self.link_everything()
        await self.store("101", SUL, DAVI, B)
        await self.person(ELISA, "7", actor=DAVI, company=B)
        await self.sell(1)
        for person in (DAVI, FABIO):
            self.assertEqual(await self.numbers(person, B), [])
        async with self.raw(ELISA, B) as session:
            self.assertEqual(await session.scalar(text("SELECT count(*) FROM pos_orders")), 0)
        self.assertEqual((await self.seen(DAVI, B))["fonte"]["ultimo_aviso_em"], None)

    async def test_losing_the_unit_the_link_or_the_connection_takes_the_sales_away(self):
        await self.link_everything()
        await self.sell(1)
        tab = await self.tab(FABIO)
        self.assertEqual(len((await tab.get(OPERATIONS)).json()["vendas"]), 1)
        self.query("UPDATE bling_person_links SET ended_at = now(), end_reason = 'removed' WHERE external_id = '7'")
        self.assertEqual((await tab.get(OPERATIONS)).json()["vendas"], [])
        await self.person()
        self.assertEqual(len((await tab.get(OPERATIONS)).json()["vendas"]), 1)
        self.reconnect()  # os códigos podem ser de outra conta: a venda some até para o proprietário
        self.assertEqual((await tab.get(OPERATIONS)).json()["vendas"], [])
        self.assertEqual((await self.seen())["vendas"], [])
        self.query(
            "UPDATE unit_memberships SET deactivated_at = now() WHERE user_id = %s AND unit_id = %s", FABIO, DEPOSITO
        )
        self.assertIn((await tab.get(OPERATIONS)).status_code, (200, 401, 403))

    async def test_the_database_refuses_even_without_the_application(self):
        await self.link_everything()
        await self.sell(1)
        await self.sell(2, seller="8")
        count = text("SELECT count(*) FROM pos_orders")
        for person, company, expected in ((ANA, A, 2), (BRUNO, A, 0), (FABIO, A, 1), (FABIO, B, 0), (None, None, 0)):
            async with self.raw(person, company) as session:
                self.assertEqual(await session.scalar(count), expected)


class ViewTests(OperationsTestCase):
    async def test_a_sale_says_where_each_thing_came_from(self):
        await self.link_everything()
        await self.sell(1)
        view = await self.seen()
        found = view["vendas"][0]
        self.assertEqual((found["etapa"], found["situacao"], found["duvida"]), ("aberta", "Em aberto", None))
        self.assertEqual(found["unidade"]["nome"], "Depósito")
        self.assertEqual((found["vendedor"]["estado"], found["vendedor"]["id"]), ("identificado", str(FABIO)))
        self.assertEqual(found["itens"], [
            {"codigo": "BOMBA-1", "descricao": "Bomba de drenagem", "quantidade": "1", "valor": "150.5"},
        ])  # fmt: skip
        self.assertIsNone(found["esperando_desde"])
        self.assertEqual(found["movimento_por"], "conferencia")  # a mudança que se leu depois do aviso
        self.assertEqual((view["inativa_apos_minutos"], view["pode_configurar"], view["incompleta"]), (20, True, False))
        self.assertEqual((view["fonte"]["conectada"], view["fonte"]["avisos"]), (True, "ligados"))
        self.assertFalse(view["fonte"]["sem_regra_de_abertas"])
        await self.follow("sem-mudanca", 1)
        self.assertEqual((await self.seen())["vendas"][0]["movimento_por"], "aviso")

    async def test_absences_are_different_from_each_other(self):
        await self.sell(1, seller="0")
        await self.sell(2, seller=None)
        await self.sell(3, seller="55")
        await self.sell(4, status=STRANGE)
        await self.sell(5, status=DONE)
        await self.sell(6, status=CANCELLED)
        await self.sell(7)
        await self.follow("exclusao", 7, "order.deleted")
        found = {one["numero"]: one for one in (await self.seen())["vendas"]}
        sellers = {number: (one["vendedor"]["estado"], one["vendedor"]["codigo"]) for number, one in found.items()}
        self.assertEqual(sellers["1"], ("sem_vendedor", None))
        self.assertEqual(sellers["2"], ("nao_informado", None))
        self.assertEqual(sellers["3"], ("nao_ligado", "55"))
        self.assertEqual([found[number]["etapa"] for number in "4567"],
                         ["desconhecida", "finalizada", "cancelada", "excluida"])  # fmt: skip
        self.assertEqual(found["4"]["situacao"], None)  # nem o nome a conta informou
        self.assertIsNone(found["1"]["unidade"])

    async def test_a_doubt_is_said_and_a_stopped_sale_keeps_its_stage(self):
        await self.follow("ev-x", 777)  # o Bling não encontra
        await self.sell(1)
        self.query(
            "UPDATE pos_orders SET last_event_at = now() - interval '3 hours', changed_at = now() - interval '3 hours'"
        )
        found = {one["numero"]: one for one in (await self.seen())["vendas"]}
        self.assertIn("não encontrou", found[None]["duvida"])
        self.assertEqual(found["1"]["etapa"], "aberta")

    async def test_the_state_of_the_events_is_never_invented(self):
        self.query("UPDATE business_rules SET ended_at = now()")
        self.assertTrue((await self.seen())["fonte"]["sem_regra_de_abertas"])
        self.assertEqual(await self.send(message(9, "parado")), 204)
        self.assertIsNotNone((await self.seen())["fonte"]["esperando_desde"])
        self.reconnect()
        source = (await self.seen())["fonte"]
        self.assertEqual(
            (source["avisos"], source["ultimo_aviso_em"], source["esperando_desde"]), ("confirmar", None, None)
        )
        self.query("UPDATE bling_connections SET status = 'disconnected', ended_at = now()")
        self.assertFalse((await self.seen())["fonte"]["conectada"])
        self.app.state.pos = self.app.state.pos.model_copy(update={"events": False})
        self.assertEqual((await self.seen())["fonte"]["avisos"], "desligados")

    async def test_old_sales_leave_the_screen(self):
        for order, status in ((1, OPEN), (2, DONE), (3, OPEN)):
            await self.sell(order, status=status)
        move = "UPDATE pos_orders SET last_event_at = {0}, changed_at = {0}, created_at = {0} WHERE order_ref IN ({1})"
        self.query(move.format("now() - interval '30 hours'", "'1', '2'"))
        self.query(move.format("now() - interval '50 hours'", "'3'"))
        self.assertEqual(await self.numbers(), ["1"])


class ChangeTests(OperationsTestCase):
    async def test_only_the_owner_changes_the_limit_and_it_is_recorded(self):
        for person in (HUGO, BRUNO, FABIO):
            answer = await (await self.tab(person)).post(f"{OPERATIONS}/inatividade", minutos=30)
            self.assertEqual((answer.status_code, answer.json()["motivo"]), (403, "sem_permissao"))
        tab = await self.tab()
        for minutes in (4, 481):
            self.assertEqual((await tab.post(f"{OPERATIONS}/inatividade", minutos=minutes)).status_code, 422)
        self.assertEqual((await tab.post(f"{OPERATIONS}/inatividade", minutos=45)).status_code, 200)
        self.assertEqual((await self.seen())["inativa_apos_minutos"], 45)
        self.assertEqual((await self.seen(DAVI, B))["inativa_apos_minutos"], 20)
        self.assertEqual(self.trail_of()[-1], ("pos_settings.changed", "succeeded"))

    async def test_who_sees_a_sale_may_ask_for_a_new_read_once_in_a_while(self):
        await self.link_everything()
        await self.sell(1)
        await self.sell(2, seller="8")
        ids = {one["numero"]: one["id"] for one in (await self.seen())["vendas"]}
        tab = await self.tab(FABIO)
        path = f"{OPERATIONS}/{ids['1']}/conferencia"
        answers = [await tab.post(path), await tab.post(path)]
        self.assertEqual([(a.status_code, a.json()["pedida"]) for a in answers], [(202, True), (202, False)])
        for other in (ids["2"], uuid.uuid4()):  # a de outra pessoa é como se não existisse
            self.assertEqual((await tab.post(f"{OPERATIONS}/{other}/conferencia")).status_code, 404)
        reads = len(self.bling.reads)
        self.assertEqual(await self.projection.check_due(), 1)
        self.assertEqual([order for _, order in self.bling.reads[reads:]], ["1"])


if __name__ == "__main__":
    unittest.main()
