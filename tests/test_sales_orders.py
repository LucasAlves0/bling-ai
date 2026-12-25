"""Consulta de pedidos de venda contra o servidor Bling simulado, com dados fictícios."""

import asyncio
import json
import unittest
from dataclasses import replace
from datetime import UTC, datetime

from app_support import COMPANY
from bling_support import (
    ACCESS_TOKEN,
    BLING_NOTE,
    CUSTOMER,
    DETAIL_PATH,
    PERIOD,
    PROVIDER_TEXT,
    STATUSES_PATH,
    SalesOrdersTestCase,
    detailed_order,
    module,
    order,
    sales_tools,
    text_result,
    transition,
)
from mcp_types import CallToolResult

from app import bling_mcp
from app.business_rules.policy import Policy
from app.business_rules.versions import RulesVersion
from app.sales_orders import SalesModuleNotFound, find_sales_module, parse_page
from app.tool_response import UnexpectedToolResponse


class ListSalesOrdersTests(SalesOrdersTestCase):
    async def test_valid_period_calls_only_the_read_tool_with_contract_parameters(self):
        await self.connect()
        self.fake.result = text_result({"data": [order(1)], "_meta": {"has_more": False}})
        response = await self.query()

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["quantidade"], 1)
        self.assertEqual(body["pedidos"][0]["numero"], 1)
        self.assertIs(body["tem_mais"], False)
        self.assertIsNone(body["proxima_pagina"])
        self.assertNotIn(CUSTOMER, response.text)  # contato não é devolvido

        self.assertEqual(len(self.fake.calls), 1)
        call = self.fake.calls[0]
        self.assertEqual(call["name"], "listSalesOrders")
        self.assertEqual(
            call["arguments"],
            {
                "dataInicial": "2026-12-01",
                "dataFinal": "2026-12-07",
                "pagina": 1,
                "limite": 100,
                "fields": ["id", "numero", "numeroLoja", "data", "total", "situacao", "loja"],
            },
        )
        self.assert_no_login()

    async def test_single_day_period_is_valid(self):
        await self.connect()
        self.assertEqual((await self.query(data_final="2026-12-01")).status_code, 200)

    async def test_pagination_follows_has_more(self):
        await self.connect()
        # has_more no _meta do JSON e, depois, no _meta do resultado MCP.
        self.fake.result = text_result({"data": [order(1), order(2)], "_meta": {"has_more": True}})
        first = (await self.query(limite=2)).json()
        self.assertEqual((first["tem_mais"], first["proxima_pagina"]), (True, 2))

        self.fake.result = text_result({"data": [order(3)]}, _meta={"has_more": False})
        second = (await self.query(limite=2, pagina=first["proxima_pagina"])).json()
        self.assertEqual((second["tem_mais"], second["proxima_pagina"]), (False, None))
        self.assertEqual([c["arguments"]["pagina"] for c in self.fake.calls], [1, 2])

    async def test_missing_has_more_is_reported_as_unknown(self):
        await self.connect()
        self.fake.result = text_result({"data": [order(1)]})
        body = (await self.query()).json()
        self.assertEqual((body["tem_mais"], body["proxima_pagina"]), (None, 2))

    async def test_empty_result(self):
        await self.connect()
        body = (await self.query()).json()
        self.assertEqual((body["quantidade"], body["pedidos"], body["proxima_pagina"]), (0, [], None))

    async def test_an_empty_page_that_promises_more_is_not_the_end_nor_a_loop(self):
        await self.connect()
        self.fake.result = text_result({"data": [], "_meta": {"has_more": True}})
        body = (await self.query(pagina=3)).json()
        self.assertEqual((body["tem_mais"], body["proxima_pagina"]), (True, None))
        self.assertIn("pode estar incompleta", body["aviso"])

    async def test_invalid_parameters_never_reach_bling(self):
        await self.connect()
        cases = [
            {"data_inicial": "01/12/2026"},
            {"data_inicial": "20261201"},
            {"data_inicial": "1764547200"},
            {"data_inicial": "2026-12-1"},
            {"data_final": "2026-02-30"},
            {"data_final": ""},
            {"data_final": "2026-12-07T00:00:00"},
            {"data_inicial": "2026-12-08"},
            {"pagina": 0},
            {"limite": 0},
            {"limite": 101},
        ]
        for params in cases:
            with self.subTest(**params):
                self.assertEqual((await self.query(**params)).status_code, 422)
        self.assertEqual((await self.http.get("/pedidos/vendas")).status_code, 422)
        self.assertEqual(self.fake.calls, [])


class StatusFilterTests(SalesOrdersTestCase):
    """O contrato declara `idsSituacoes`, mas o filtro nunca foi observado no Bling real: a resposta é conferida."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.connect()
        self.fake.results = {
            "listStatusModules": text_result({"data": [module(20, "Vendas", "")]}),
            "listStatusModuleTransitions": text_result({"data": [transition((9, "Atendido"), (6, "Em aberto"))]}),
            "listSalesOrders": text_result(
                {"data": [{**order(1), "situacao": {"id": 9}}], "_meta": {"has_more": True}}
            ),
        }

    def sent(self) -> list[dict]:
        return [call["arguments"] for call in self.fake.calls if call["name"] == "listSalesOrders"]

    def rule(self, **policy) -> None:
        self.rules.return_value = RulesVersion(Policy.model_validate({"incluidas": [{"nome": "Atendido"}], **policy}))

    async def test_only_the_chosen_statuses_are_asked_and_returned(self):
        body = (await self.query(situacoes=[9, 6, 9])).json()
        self.assertEqual(self.sent()[0]["idsSituacoes"], [6, 9])
        self.assertEqual((body["situacoes"], body["quantidade"], body["proxima_pagina"]), ([6, 9], 1, 2))
        self.assertEqual((await self.query()).json()["situacoes"], [])
        self.assertNotIn("idsSituacoes", self.sent()[1])

    async def test_a_filter_the_erp_ignores_is_an_error_and_not_a_shorter_list(self):
        for wrong in ({"id": 6}, None, {}):
            self.fake.results["listSalesOrders"] = text_result({"data": [{**order(1), "situacao": wrong}]})
            with self.subTest(status=wrong), self.assertLogs("uvicorn.error", "ERROR"):
                answer = await self.query(situacoes=9)
                self.assertEqual(answer.status_code, 502)
                self.assertIn("não respeitou o filtro", answer.json()["detail"])

    async def test_a_contract_without_the_filter_stops_only_the_filtered_query(self):
        self.fake.tools = sales_tools()
        del self.fake.tools[0]["inputSchema"]["properties"]["idsSituacoes"]
        with self.assertLogs("uvicorn.error", "ERROR"):
            answer = await self.query(situacoes=9)
        self.assertEqual(answer.status_code, 502)
        self.assertIn("Consulte o período sem ele", answer.json()["detail"])
        self.assertEqual(self.sent(), [])  # nada foi enviado
        self.assertEqual((await self.query()).status_code, 200)

    async def test_a_group_comes_from_the_rules_of_the_company(self):
        body = (await self.query(grupo="incluidas")).json()
        self.assertEqual(body["situacoes"], [9])
        answer = await self.query(grupo="abertas")
        self.assertEqual(answer.status_code, 422)
        self.assertIn("ainda não definiu", answer.json()["detail"])
        self.rule(abertas=[{"nome": "Em aberto"}])
        self.fake.results["listSalesOrders"] = text_result({"data": [{**order(1), "situacao": {"id": 6}}]})
        self.assertEqual((await self.query(grupo="abertas")).json()["situacoes"], [6])
        self.rule(abertas=[{"nome": "Pendente"}])
        with self.assertLogs("uvicorn.error", "ERROR"):
            answer = await self.query(grupo="abertas")
        self.assertEqual(answer.status_code, 502)
        self.assertIn("“Pendente” não foi encontrada", answer.json()["detail"])

    async def test_invalid_filters_never_reach_bling(self):
        for wrong in ({"situacoes": 0}, {"situacoes": "x"}, {"situacoes": list(range(1, 52))}, {"grupo": "outro"}):
            with self.subTest(wrong=wrong):
                self.assertEqual((await self.query(**wrong)).status_code, 422)
        self.assertEqual((await self.query(situacoes=9, grupo="incluidas")).status_code, 422)
        self.assertEqual(self.fake.calls, [])


class SalesOrderDetailTests(SalesOrdersTestCase):
    async def test_detail_uses_internal_id_and_drops_contact_data(self):
        await self.connect()
        self.fake.result = text_result({"data": detailed_order(1)})
        response = await self.http.get(DETAIL_PATH)

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json(),
            {
                "id": 1001,
                "numero": 1,
                "numeroLoja": "",
                "data": "2026-12-02",
                "dataSaida": "2026-12-03",
                "dataPrevista": None,
                "totalProdutos": 12.5,
                "outrasDespesas": 0,
                "total": 10.5,
                "desconto": {"valor": 2, "unidade": "REAL"},
                "frete": 0,
                "situacao": {"id": 9, "valor": 1},
                "loja": {"id": 5, "unidadeNegocio": {"id": 6}},
                "itens": [
                    {
                        "codigo": "COD-1",
                        "descricao": "Produto Fictício",
                        "unidade": "UN",
                        "quantidade": 2,
                        "valor": 6.25,
                        "desconto": 0,
                    }
                ],
            },
        )
        self.assertEqual(
            [(c["name"], c["arguments"]) for c in self.fake.calls], [("getSalesOrder", {"idPedidoVenda": 1001})]
        )

    async def test_optional_blocks_may_be_missing(self):
        await self.connect()
        self.fake.result = text_result({"data": {"id": 1001, "numero": 1}})
        body = (await self.http.get(DETAIL_PATH)).json()
        self.assertEqual((body["itens"], body["situacao"], body["loja"], body["frete"]), ([], None, None, None))

    async def test_missing_order_returns_404(self):
        await self.connect()
        # Mesmo formato observado no Bling real, com textos fictícios.
        error = json.dumps(
            {
                "body": {
                    "error": {"type": "RESOURCE_NOT_FOUND", "message": PROVIDER_TEXT, "description": PROVIDER_TEXT}
                },
                "error": True,
                "status": 404,
            }
        )
        for result in (
            {"content": [{"type": "text", "text": error}], "isError": True},
            text_result({"data": None}),
        ):
            self.fake.result = result
            response = await self.http.get(DETAIL_PATH)
            self.assertEqual(response.status_code, 404)
            self.assertNotIn(PROVIDER_TEXT, response.text)

    async def test_different_order_is_rejected(self):
        await self.connect()
        self.fake.result = text_result({"data": detailed_order(2)})
        self.assertEqual((await self.http.get(DETAIL_PATH)).status_code, 502)

    async def test_invalid_id_never_reaches_bling(self):
        await self.connect()
        for order_id in ("0", "-1", "abc", "1.5"):
            self.assertEqual((await self.http.get(f"/pedidos/vendas/{order_id}")).status_code, 422)
        self.assertEqual(self.fake.calls, [])


class SalesStatusesTests(SalesOrdersTestCase):
    async def test_statuses_come_from_the_sales_module(self):
        await self.connect()
        self.fake.results = {
            "listStatusModules": text_result(
                {
                    "data": [
                        module(10, "Compras", "Pedidos de Compra"),
                        module(20, "Vendas", "Pedidos de Venda"),
                    ]
                }
            ),
            "listStatusModuleTransitions": text_result(
                {
                    "data": [
                        transition((6, "Situação A"), (9, "Situação B")),
                        transition((9, "Situação B"), (500, "Situação Própria")),
                    ]
                }
            ),
        }
        response = await self.http.get(STATUSES_PATH)
        self.assertEqual(
            response.json(),
            {
                "id_modulo": 20,
                "situacoes": [
                    {"id": 6, "nome": "Situação A"},
                    {"id": 9, "nome": "Situação B"},
                    {"id": 500, "nome": "Situação Própria"},
                ],
            },
        )
        self.assertEqual(
            [(c["name"], c["arguments"]) for c in self.fake.calls],
            [
                ("listStatusModules", {}),
                ("listStatusModuleTransitions", {"idModuloSistema": 20}),
            ],
        )

    async def test_no_transitions_returns_empty_list(self):
        await self.connect()
        self.fake.results = {"listStatusModules": text_result({"data": [module(20, "Vendas", "Pedidos de Venda")]})}
        self.assertEqual((await self.http.get(STATUSES_PATH)).json()["situacoes"], [])


class SalesOrdersFailureTests(SalesOrdersTestCase):
    async def query_failing(self, status_code: int, path: str = "/pedidos/vendas", logged: str = "") -> str:
        with self.assertLogs("uvicorn.error", level="INFO") as app_log:
            response = await self.http.get(path, params=PERIOD)
        self.assertEqual(response.status_code, status_code, response.text)
        for text in (response.text, "\n".join(app_log.output), self.sdk_log.getvalue()):
            for value in (PROVIDER_TEXT, CUSTOMER, ACCESS_TOKEN):
                self.assertNotIn(value, text)
        detail = response.json()["detail"]
        self.assertIn(logged, "\n".join(app_log.output))
        self.assertNotRegex(detail, r"HTTP|MCP|JSON|OPENAI|código -?\d|blocos=")  # isso é para o log
        return detail

    async def test_tool_error(self):
        await self.connect()
        self.fake.result = {"content": [{"type": "text", "text": f"{PROVIDER_TEXT} {CUSTOMER}"}], "isError": True}
        self.assertIn("não conseguiu", await self.query_failing(502))

    async def test_protocol_error(self):
        await self.connect()
        self.fake.rpc_error = {"code": -32603, "message": PROVIDER_TEXT}
        self.assertIn("não conseguiu", await self.query_failing(502, logged="-32603"))

    async def test_unexpected_format_describes_only_the_structure(self):
        await self.connect()
        self.fake.result = text_result({"mensagem": f"{PROVIDER_TEXT} {CUSTOMER}"})
        self.assertIn("não reconhece", await self.query_failing(502, logged="blocos=text; json=dict"))

    async def test_detail_and_statuses_hide_provider_errors(self):
        await self.connect()
        self.fake.result = {"content": [{"type": "text", "text": f"{PROVIDER_TEXT} {CUSTOMER}"}], "isError": True}
        for path in (DETAIL_PATH, STATUSES_PATH):
            with self.subTest(path=path):
                self.assertIn("não conseguiu", await self.query_failing(502, path))
        self.fake.result = text_result({"mensagem": f"{PROVIDER_TEXT} {CUSTOMER}"})
        for path in (DETAIL_PATH, STATUSES_PATH):
            with self.subTest(path=path):
                self.assertIn("não reconhece", await self.query_failing(502, path, "formato de resposta inesperado"))

    async def test_sales_module_must_be_identified(self):
        await self.connect()
        self.fake.results["listStatusModules"] = text_result({"data": [module(10, "Compras", PROVIDER_TEXT)]})
        self.assertIn("módulo", await self.query_failing(502, STATUSES_PATH))
        self.assertEqual([c["name"] for c in self.fake.calls], ["listStatusModules"])

    async def test_timeout(self):
        await self.connect()
        self.fake.call_delay = 0.6
        self.addCleanup(setattr, bling_mcp, "QUERY_TIMEOUT_SECONDS", bling_mcp.QUERY_TIMEOUT_SECONDS)
        bling_mcp.QUERY_TIMEOUT_SECONDS = 0.2
        self.assertIn("tempo limite", await self.query_failing(504))


class SalesOrdersAuthorizationTests(SalesOrdersTestCase):
    def expire(self) -> None:
        mine = self.store.companies[COMPANY]
        mine.authorization = replace(mine.authorization, expires_at=datetime.now(UTC))

    async def assert_must_reconnect(self) -> None:
        response = await self.query()
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("POST /auth/bling/connect", response.json()["detail"])
        self.assert_no_login()

    async def test_without_connection_nothing_is_requested(self):
        await self.assert_must_reconnect()
        for path in (DETAIL_PATH, STATUSES_PATH):
            self.assertEqual((await self.http.get(path)).status_code, 409)
        self.assertEqual(self.fake.mcp_methods, [])

    async def test_revoked_access_asks_to_reconnect_and_reconnecting_works(self):
        await self.connect()
        self.fake.accepted_token = "nenhum"
        await self.assert_must_reconnect()

        await self.connect()
        self.assertEqual((await self.query()).status_code, 200)

    async def test_access_revoked_in_the_middle_of_the_query(self):
        await self.connect()
        self.fake.revoke_before_call = True
        await self.assert_must_reconnect()
        self.assertEqual(self.fake.calls, [])

    async def test_expired_token_is_renewed_without_browser(self):
        await self.connect()
        self.expire()
        self.assertEqual((await self.query()).status_code, 200)
        self.assertEqual(self.fake.token_requests[-1]["grant_type"], "refresh_token")
        self.assert_no_login()

    async def test_query_while_connecting_does_not_wait_for_login(self):
        await self.http.post("/auth/bling/connect")
        await self.authorization_url()
        response = await asyncio.wait_for(self.query(), 2)
        self.assertEqual(response.status_code, 409)

    async def test_write_tools_are_blocked(self):
        await self.connect()
        for name in ("createSalesOrder", "updateSalesOrderStatus", "manageSalesOrderStock", "generateSalesOrderNfe"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                await self.connection.reading().call_read_tool(name, {})
        self.assertEqual(self.fake.calls, [])


class FindSalesModuleTests(unittest.TestCase):
    def test_ambiguous_or_missing_module_is_rejected(self):
        self.assertEqual(find_sales_module([module(20, "VENDAS", "")]), 20)
        for modules in ([], [module(1, "Propostas", "")], [module(1, "Vendas", ""), module(2, "Vendas", "")]):
            with self.assertRaises(SalesModuleNotFound):
                find_sales_module(modules)


class ParsePageTests(unittest.TestCase):
    def parse(self, **result: object):
        return parse_page(CallToolResult.model_validate(result))

    def test_structured_content_and_null_data(self):
        page = self.parse(content=[], structuredContent={"data": [order(7)], "_meta": {"has_more": True}})
        self.assertEqual((page.orders[0]["numero"], page.has_more), (7, True))
        self.assertEqual(self.parse(**text_result({"data": None})).orders, [])

    def test_json_with_and_without_trailing_note(self):
        payload = {"_meta": {"has_more": True}, "data": [order(1)]}
        for note in ("", BLING_NOTE):
            with self.subTest(note=bool(note)):
                page = self.parse(**text_result(payload, note=note))
                self.assertEqual((len(page.orders), page.has_more), (1, True))

    def test_text_that_is_not_json_is_rejected(self):
        truncated = json.dumps({"data": [order(1)]})[:-5]
        for text in (PROVIDER_TEXT, "3 pedidos", truncated, ""):
            with self.subTest(text=text[:10]), self.assertRaises(UnexpectedToolResponse):
                self.parse(content=[{"type": "text", "text": text}])


if __name__ == "__main__":
    unittest.main()
