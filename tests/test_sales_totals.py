"""Total por período: critérios, paginação e falha em uma página posterior."""

import json
import unittest
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

import httpx2
from bling_support import CUSTOMER, PERIOD, PROVIDER_TEXT, module, order, text_result, transition
from chat_support import ChatTestCase, function_call

from app import chat_model
from app import sales_service as router
from app.business_rules.policy import Policy
from app.business_rules.versions import RulesVersion
from app.sales_totals import InvalidOrder, TotalAccumulator

# IDs fictícios: o cálculo precisa achar a situação pelo nome no catálogo.
DONE, OPEN, CANCELED, RETURNED = 71, 72, 73, 74
START, END = date(2026, 12, 1), date(2026, 12, 7)


def sale(number: int, total: object = 10.5, status: int = DONE, **extra: object) -> dict:
    return {**order(number), "total": total, "situacao": {"id": status, "valor": 1}, **extra}


def page(orders: list[dict], has_more: bool | None = False) -> dict:
    return text_result({"data": orders, "_meta": {} if has_more is None else {"has_more": has_more}})


TOOL_ERROR = {"content": [{"type": "text", "text": f"{PROVIDER_TEXT} {CUSTOMER}"}], "isError": True}


class TotalTestCase(ChatTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.connect()
        self.fake.results = {
            "listStatusModules": text_result({"data": [module(20, "Vendas", "Pedidos de Venda")]}),
            "listStatusModuleTransitions": text_result(
                {
                    "data": [
                        transition((OPEN, "Em aberto"), (DONE, "Atendido")),
                        transition((CANCELED, "Cancelado"), (RETURNED, "Em devolução")),
                    ]
                }
            ),
        }

    async def total(self, status_code: int = 200, **params: str) -> dict:
        response = await self.http.get("/pedidos/vendas/total", params={**PERIOD, **params})
        self.assertEqual(response.status_code, status_code, response.text)
        for value in (CUSTOMER, PROVIDER_TEXT):
            self.assertNotIn(value, response.text)
        return response.json()

    def pages_read(self) -> list[int]:
        return [c["arguments"]["pagina"] for c in self.fake.calls if c["name"] == "listSalesOrders"]


class SalesTotalTests(TotalTestCase):
    async def test_sums_only_fulfilled_orders_from_every_page(self):
        self.fake.pages = [
            page([sale(1, 0.1), sale(2, 99, OPEN), sale(3, 0.2)], True),
            page([sale(4, 500, CANCELED), sale(5, 700, RETURNED), sale(6, 1000)], True),
            page([sale(7, 5, loja={"id": 999})]),
        ]
        total = await self.total()
        self.assertLess(datetime.now(UTC) - datetime.fromisoformat(total.pop("calculado_em")), timedelta(minutes=1))
        self.assertEqual(
            total,
            {
                "data_inicial": "2026-12-01",
                "data_final": "2026-12-07",
                "completo": True,
                "motivo_incompleto": None,
                "precisa_reconectar": False,
                "quantidade": 4,
                "valor": "1005.30",
                "ticket_medio": "251.33",
                "moeda": "BRL",
                "pedidos_consultados": 7,
                "paginas_consultadas": 3,
                "situacoes_desconhecidas": 0,
                "escopo": "empresa",
                "origem": "bling",
                "criterios": {
                    "situacoes": ["Atendido"],
                    "data": "Data do pedido",
                    "valor": "Campo total do pedido no Bling",
                    "lojas": "Todas as lojas somadas",
                },
                "regra": {"versao": 0, "publicada_em": None, "substituida": False},
            },
        )
        self.assertEqual(self.pages_read(), [1, 2, 3])
        self.assertTrue(all(c["arguments"]["limite"] == 100 for c in self.fake.calls if c["name"] == "listSalesOrders"))

    async def test_empty_period(self):
        self.fake.pages = [page([])]
        body = await self.total()
        self.assertEqual((body["completo"], body["quantidade"], body["valor"]), (True, 0, "0.00"))

    async def test_without_indicator_reads_until_an_empty_page(self):
        self.fake.pages = [page([sale(1)], None), page([], None)]
        self.assertEqual(((await self.total())["completo"], self.pages_read()), (True, [1, 2]))

    async def test_an_empty_page_that_promises_more_is_not_a_complete_total(self):
        self.fake.pages = [page([sale(1)], True), page([], True)]
        with self.assertLogs("uvicorn.error", "WARNING"):
            body = await self.total()
        self.assertEqual((body["completo"], body["quantidade"]), (False, 1))

    async def test_order_repeated_between_pages_counts_once(self):
        self.fake.pages = [page([sale(1), sale(2)], True), page([sale(2), sale(3)])]
        body = await self.total()
        self.assertEqual((body["quantidade"], body["valor"], body["pedidos_consultados"]), (3, "31.50", 3))

    async def test_failure_after_the_first_page_is_reported_as_incomplete(self):
        self.fake.pages = [page([sale(1)], True), TOOL_ERROR]
        body = await self.total()
        self.assertEqual((body["completo"], body["quantidade"], body["valor"]), (False, 1, "10.50"))
        self.assertIn("página 2", body["motivo_incompleto"])
        self.assertFalse(body["precisa_reconectar"])

    async def test_authorization_lost_after_the_first_page(self):
        self.fake.pages = [page([sale(1)], True), page([sale(2)])]
        original = router.list_sales_orders

        async def revoke_on_second(bling, start, end, number, limit, statuses):
            self.fake.revoke_before_call = number == 2
            return await original(bling, start, end, number, limit, statuses)

        with (
            patch.object(router, "list_sales_orders", revoke_on_second),
            patch.object(self.fake, "token", lambda request: httpx2.Response(400, json={"error": "invalid_grant"})),
        ):
            body = await self.total()
        self.assertEqual((body["completo"], body["precisa_reconectar"], body["quantidade"]), (False, True, 1))

    async def test_failure_before_any_sum_is_an_error(self):
        self.fake.pages = [TOOL_ERROR]
        await self.total(502)

    async def test_order_without_required_data_makes_the_total_incomplete(self):
        self.fake.pages = [page([sale(1)], True), page([sale(2), sale(3, None)])]
        body = await self.total()
        self.assertEqual((body["completo"], body["quantidade"], body["valor"]), (False, 1, "10.50"))

    async def test_amount_too_large_for_a_float_makes_the_total_incomplete(self):
        # O JSON aceita inteiros de qualquer tamanho; este chegava à API como erro 500.
        for broken in (10**350, -(10**350)):
            with self.subTest(sign=broken > 0):
                self.fake.pages = [page([sale(1)], True), page([sale(2), sale(3, broken)])]
                body = await self.total()
                self.assertEqual((body["completo"], body["quantidade"], body["valor"]), (False, 1, "10.50"))
                self.assertIn("página 2", body["motivo_incompleto"])

    async def test_pagination_that_never_ends_is_incomplete(self):
        self.fake.pages = [page([sale(1)], True), page([sale(1)], True)]
        self.assertFalse((await self.total())["completo"])
        self.fake.pages = [page([sale(1)], True), page([sale(2)], True), page([sale(3)])]
        with patch.object(router, "MAX_TOTAL_PAGES", 2):
            body = await self.total()
        self.assertEqual((body["completo"], body["quantidade"]), (False, 2))

    async def test_status_missing_from_the_catalog_stops_the_calculation(self):
        self.fake.results["listStatusModuleTransitions"] = text_result(
            {"data": [transition((9, "Em aberto"), (10, "Verificado"))]}
        )
        self.assertIn("Atendido", (await self.total(502))["detail"])
        self.assertEqual(self.pages_read(), [])

    async def test_invalid_period_never_reaches_bling(self):
        for params in ({"data_inicial": "2026-12-08"}, {"data_final": "07/12/2026"}):
            await self.total(422, **params)
        self.assertEqual(self.fake.calls, [])

    async def test_what_cannot_be_trusted_is_said_with_the_coverage(self):
        self.fake.pages = [page([sale(1), sale(2, 9, 999)], True), page([sale(1, 11), sale(3)])]
        with self.assertLogs("uvicorn.error", "WARNING"):
            body = await self.total()  # o pedido 1 mudou de valor entre as duas páginas
        self.assertIn("mudou no Bling", body["motivo_incompleto"])
        covered = [
            body[name] for name in ("completo", "paginas_consultadas", "situacoes_desconhecidas", "ticket_medio")
        ]
        self.assertEqual(covered, [False, 1, 1, None])

    async def test_no_orders_have_no_average(self):
        self.fake.pages = [page([])]
        self.assertIsNone((await self.total())["ticket_medio"])

    async def test_pages_share_one_session_and_still_take_their_turns(self):
        """Medição da DT-05. Antes, cada chamada se apresentava de novo: 35 requisições para três páginas."""
        self.fake.pages = [page([sale(1)], True), page([sale(2)], True), page([sale(3)])]
        turns = self.store.turns
        self.fake.mcp_methods.clear()
        await self.total()
        methods = self.fake.mcp_methods
        # O SDK lê o catálogo outra vez, para conferir a primeira resposta.
        self.assertEqual((methods.count("initialize"), methods.count("tools/list")), (1, 2))
        self.assertEqual((methods.count("tools/call"), self.store.turns - turns), (5, 5))


class ComparisonTests(TotalTestCase):
    PERIODS = {
        "data_inicial": "2026-12-01", "data_final": "2026-12-07",
        "base_inicial": "2026-11-24", "base_final": "2026-11-30",
    }  # fmt: skip

    async def compare(self, *pages: dict, status: int = 200, **changes: str) -> dict:
        params = {**self.PERIODS, **changes}
        self.fake.by_start = dict(zip((params["data_inicial"], params["base_inicial"]), pages, strict=False))
        answer = await self.http.get("/pedidos/vendas/comparacao", params=params)
        self.assertEqual(answer.status_code, status, answer.text)
        return answer.json()

    async def test_difference_and_percentage_with_the_same_rule(self):
        body = await self.compare(page([sale(1, 150), sale(2, 0.3)]), page([sale(8, 100, data="2026-11-25")]))
        self.assertEqual((body["atual"]["valor"], body["base"]["valor"]), ("150.30", "100.00"))
        self.assertEqual((body["diferenca_valor"], body["variacao_percentual"]), ("50.30", "50.3"))
        self.assertEqual((body["diferenca_quantidade"], body["motivo"], body["aviso"]), (1, None, None))
        self.assertEqual(body["atual"]["regra"], body["base"]["regra"])
        asked = [c["arguments"]["dataInicial"] for c in self.fake.calls if c["name"] == "listSalesOrders"]
        self.assertEqual(asked, ["2026-12-01", "2026-11-24"])

    async def test_there_is_no_percentage_over_zero_or_over_a_part(self):
        old = {"data": "2026-11-25"}
        for base, reason, difference in (
            (page([]), "somou zero", "10.50"),
            (page([sale(8, -5, **old)]), "negativo", "15.50"),
            (page([sale(8, None, **old)]), "não foi somado por inteiro", None),
        ):
            with self.subTest(reason=reason):
                body = await self.compare(page([sale(1)]), base)
                self.assertIsNone(body["variacao_percentual"])
                self.assertIn(reason, body["motivo"])
                self.assertEqual(body["diferenca_valor"], difference)
        body = await self.compare(page([]), page([sale(8, 100, **old)]))
        self.assertEqual(body["variacao_percentual"], "-100.0")

    async def test_windows_that_do_not_match_are_pointed_out(self):
        body = await self.compare(page([]), page([]), base_inicial="2026-11-30", base_final="2026-12-02")
        self.assertIn("durações diferentes: 7 e 3 dias", body["aviso"])
        self.assertIn("dias em comum", body["aviso"])
        self.fake.calls.clear()
        await self.compare(status=422, base_final="2026-11-01")
        self.assertEqual(self.fake.calls, [])


class RelativePeriodTests(TotalTestCase):
    async def test_dates_come_only_from_what_the_company_defined(self):
        path = "/pedidos/vendas/periodos"
        self.assertEqual((await self.http.get(path)).json(), {"fuso": None, "periodos": []})
        defined = {"fuso": "America/Sao_Paulo", "semana_comeca_em": "segunda", "vai_ate": "fim"}
        policy = Policy.model_validate({"incluidas": [{"nome": "Atendido"}], "periodos": defined})
        self.rules.return_value = RulesVersion(policy)
        body = (await self.http.get(path)).json()
        self.assertEqual([period["nome"] for period in body["periodos"]], ["hoje", "semana", "mes"])
        today = datetime.now(ZoneInfo("America/Sao_Paulo")).date().isoformat()
        self.assertIn(today, {body["periodos"][0]["data_inicial"], body["periodos"][0]["data_final"]})
        self.assertEqual(self.fake.calls, [])


class ChatTotalTests(TotalTestCase):
    async def ask_total(
        self, message: str = "Quanto vendemos entre 1 e 7 de dezembro de 2026?", **arguments: object
    ) -> dict:
        period = {"data_inicial": "2026-12-01", "data_final": "2026-12-07", **arguments}
        self.model.output = [function_call(period, chat_model.TOTAL_SALES)]
        response = await self.ask(message)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def test_answer_has_the_same_total_as_the_endpoint(self):
        self.fake.pages = [page([sale(1, 1234.5), sale(2, 8, CANCELED)], True), page([sale(3, 1000000)])]
        body = await self.ask_total()
        self.assertEqual((body["tipo"], body["consulta"]), ("total", None))
        self.assertEqual(
            body["resposta"],
            "Foram 2 pedidos atendidos entre 01/12/2026 e 07/12/2026, somando R$ 1.001.234,50.",
        )
        again = await self.total()
        for total in (body["total"], again):
            total.pop("calculado_em")
        self.assertEqual(body["total"], again)
        # O modelo foi chamado uma vez, antes da consulta, e não recebeu o resultado.
        self.assertEqual(len(self.model.requests), 1)
        self.assertEqual(self.model.requests[0]["input"], "Quanto vendemos entre 1 e 7 de dezembro de 2026?")

    async def test_incomplete_total_is_explicit_in_the_answer(self):
        self.fake.pages = [page([sale(1)], True), TOOL_ERROR]
        body = await self.ask_total()
        self.assertFalse(body["total"]["completo"])
        self.assertTrue(body["resposta"].startswith("Cálculo incompleto"))
        self.assertIn("Não use como total", body["resposta"])

    async def test_period_rules_also_apply_to_the_total(self):
        self.assertEqual((await self.ask_total(data_final=None))["tipo"], "periodo_necessario")
        self.assertEqual((await self.ask_total(data_inicial="2026-12-08"))["tipo"], "periodo_necessario")  # não dito
        backwards = await self.ask_total("Quanto vendemos de 08/12/2026 a 07/12/2026?", data_inicial="2026-12-08")
        self.assertEqual(backwards["tipo"], "parametros_invalidos")
        self.assertEqual((await self.ask_total(limite=5))["tipo"], "parametros_invalidos")
        self.assertEqual(self.fake.calls, [])


class TotalAccumulatorTests(unittest.TestCase):
    def accumulator(self) -> TotalAccumulator:
        return TotalAccumulator(START, END, frozenset({DONE}))

    def test_decimal_sum_and_period_limits(self):
        totals = self.accumulator()
        totals.add_page([sale(n, 0.1) for n in range(10)])
        days = {20: "2026-12-07", 21: "2026-11-30", 22: "2026-12-08"}
        totals.add_page([sale(n, 1, data=day) for n, day in days.items()])
        self.assertEqual((totals.count, totals.amount), (11, Decimal("2.00")))

    def test_invalid_page_is_not_partially_counted(self):
        totals = self.accumulator()
        for broken in (
            {"total": "10"},
            {"total": True},
            {"total": float("nan")},
            {"total": 1e30},
            {"data": "0000-00-00"},
            {"situacao": None},
            {"id": None},
        ):
            with self.subTest(broken=json.dumps(broken)), self.assertRaises(InvalidOrder):
                totals.add_page([sale(1), {**sale(2), **broken}])
        self.assertEqual((totals.count, totals.amount, totals.orders_read), (0, Decimal("0.00"), 0))

    def test_unusable_amounts_are_invalid_orders(self):
        limit = 10**12
        for broken in (
            10**350,
            -(10**350),
            limit,
            -limit,
            float(limit),
            float("inf"),
            float("-inf"),
            float("nan"),
            True,
            False,
            "10",
            "",
            None,
            [10],
            {"valor": 10},
        ):
            totals = self.accumulator()
            with self.subTest(type=type(broken).__name__, text=str(broken)[:12]):
                with self.assertRaises(InvalidOrder):
                    totals.add_page([sale(1), sale(2, broken)])
                self.assertEqual((totals.count, totals.amount, totals.orders_read), (0, Decimal("0.00"), 0))

    def test_amounts_inside_the_limit_keep_their_precision(self):
        for amount, expected in (
            (999_999_999_999, "999999999999.00"),
            (-999_999_999_999, "-999999999999.00"),
            (999_999_999_999.99, "999999999999.99"),
            (0, "0.00"),
            (-0.01, "-0.01"),
            (0.005, "0.01"),
            (1.004, "1.00"),
            (1e-7, "0.00"),
        ):
            with self.subTest(amount=amount):
                totals = self.accumulator()
                totals.add_page([sale(1, amount)])
                self.assertEqual((totals.count, str(totals.amount)), (1, expected))


if __name__ == "__main__":
    unittest.main()
