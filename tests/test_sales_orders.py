"""Consulta de pedidos de venda contra o servidor Bling simulado, com dados fictícios."""

import asyncio
import json
import time
import unittest
from urllib.parse import parse_qs

import httpx2
from mcp_types import CallToolResult
from test_mcp_flow import ACCESS_TOKEN, FakeBling, McpFlowTestCase

from app import bling_mcp
from app.sales_orders import SalesModuleNotFound, find_sales_module, parse_page
from app.tool_response import UnexpectedToolResponse

CUSTOMER = "Cliente Fictício da Silva"
PROVIDER_TEXT = "detalhe-interno-ficticio"
RENEWED_TOKEN = "token-renovado-ficticio"
PERIOD = {"data_inicial": "2026-12-01", "data_final": "2026-12-07"}


def order(number: int) -> dict:
    return {
        "id": 1000 + number, "numero": number, "data": "2026-12-02", "total": 10.5,
        "situacao": {"id": 9, "valor": 1}, "contato": {"id": 1, "nome": CUSTOMER},
    }


# O Bling real acrescenta uma nota em texto depois do JSON.
BLING_NOTE = "\n---\nNota: resultado com campos selecionados (id, numero). Omita o parametro fields."


DETAIL_PATH = "/pedidos/vendas/1001"
STATUSES_PATH = "/pedidos/vendas/situacoes"


def module(module_id: int, name: str, description: str) -> dict:
    return {"id": module_id, "nome": name, "descricao": description, "criarSituacoes": True}


def transition(origin: tuple[int, str], target: tuple[int, str]) -> dict:
    def status(value: tuple[int, str]) -> dict:
        return {"id": value[0], "nome": value[1]}
    return {"id": 1, "ativo": True, "situacaoOrigem": status(origin), "situacaoDestino": status(target)}


def detailed_order(number: int) -> dict:
    """Todos os dados pessoais previstos no contrato, para conferir que são descartados."""
    return {
        **order(number), "numeroLoja": "", "dataSaida": "2026-12-03", "dataPrevista": "0000-00-00",
        "totalProdutos": 12.5, "outrasDespesas": 0, "desconto": {"valor": 2, "unidade": "REAL"},
        "contato": {"id": 1, "nome": CUSTOMER, "numeroDocumento": "00000000000"},
        "loja": {"id": 5, "unidadeNegocio": {"id": 6}},
        "observacoes": CUSTOMER, "observacoesInternas": CUSTOMER, "vendedor": {"id": 3},
        "itens": [{
            "id": 77, "codigo": "COD-1", "descricao": "Produto Fictício", "descricaoDetalhada": CUSTOMER,
            "unidade": "UN", "quantidade": 2, "valor": 6.25, "desconto": 0, "produto": {"id": 8},
        }],
        "parcelas": [{"id": 1, "observacoes": CUSTOMER}],
        "transporte": {"frete": 0, "contato": {"nome": CUSTOMER}, "etiqueta": {"nome": CUSTOMER, "endereco": CUSTOMER}},
    }


def text_result(payload: object, note: str = BLING_NOTE, **extra: object) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(payload) + note}], **extra}


class SalesBling(FakeBling):
    """Acrescenta as ferramentas de vendas, revogação e renovação de acesso."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[dict] = []
        self.result: dict = text_result({"data": []})
        self.results: dict[str, dict] = {}  # por ferramenta; sem entrada, usa `result`
        self.pages: list[dict] = []  # páginas de listSalesOrders, na ordem; vazia, usa `result`
        self.rpc_error: dict | None = None
        self.accepted_token = ACCESS_TOKEN
        self.revoke_before_call = False
        self.call_delay = 0.0

    def transport(self) -> httpx2.MockTransport:
        async def handle(request: httpx2.Request) -> httpx2.Response:
            if self.call_delay and b"tools/call" in request.content:
                await asyncio.sleep(self.call_delay)
            return self.handle(request)
        return httpx2.MockTransport(handle)

    def token(self, request: httpx2.Request) -> httpx2.Response:
        form = parse_qs(request.content.decode())
        if form.get("grant_type") != ["refresh_token"]:
            self.accepted_token = ACCESS_TOKEN
            return super().token(request)
        self.token_requests.append({"grant_type": "refresh_token"})
        self.accepted_token = RENEWED_TOKEN
        return httpx2.Response(200, json={"access_token": RENEWED_TOKEN, "token_type": "Bearer", "expires_in": 3600})

    def mcp(self, request: httpx2.Request) -> httpx2.Response:
        if self.revoke_before_call and b"tools/call" in request.content:
            self.accepted_token = "nenhum"
        if request.headers.get("authorization") == f"Bearer {self.accepted_token}":
            request.headers["authorization"] = f"Bearer {ACCESS_TOKEN}"
        else:
            request.headers.pop("authorization", None)
            return super().mcp(request)
        message = json.loads(request.content) if request.method == "POST" else {}
        if message.get("method") != "tools/call":
            return super().mcp(request)
        self.mcp_methods.append("tools/call")
        self.calls.append(message["params"])
        name = message["params"]["name"]
        result = self.results.get(name, self.result)
        if name == "listSalesOrders" and self.pages:
            result = self.pages[message["params"]["arguments"]["pagina"] - 1]
        body = {"error": self.rpc_error} if self.rpc_error else {"result": result}
        return httpx2.Response(200, json={"jsonrpc": "2.0", "id": message["id"], **body})


class SalesOrdersTestCase(McpFlowTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.fake = self.use(SalesBling())

    async def connect(self) -> None:
        await self.start_and_authorize(self.fake)
        self.assertEqual((await self.finished_status())["status"], "succeeded")
        self.browser.reset_mock()

    async def query(self, **params: object):
        return await self.http.get("/pedidos/vendas", params={**PERIOD, **params})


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
        self.assertEqual(call["arguments"], {
            "dataInicial": "2026-12-01", "dataFinal": "2026-12-07", "pagina": 1, "limite": 100,
            "fields": ["id", "numero", "numeroLoja", "data", "total", "situacao", "loja"],
        })
        self.browser.assert_not_awaited()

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

    async def test_invalid_parameters_never_reach_bling(self):
        await self.connect()
        cases = [
            {"data_inicial": "01/12/2026"}, {"data_inicial": "20261201"}, {"data_inicial": "1764547200"},
            {"data_inicial": "2026-12-1"}, {"data_final": "2026-02-30"}, {"data_final": ""},
            {"data_final": "2026-12-07T00:00:00"}, {"data_inicial": "2026-12-08"},
            {"pagina": 0}, {"limite": 0}, {"limite": 101},
        ]
        for params in cases:
            with self.subTest(**params):
                self.assertEqual((await self.query(**params)).status_code, 422)
        self.assertEqual((await self.http.get("/pedidos/vendas")).status_code, 422)
        self.assertEqual(self.fake.calls, [])


class SalesOrderDetailTests(SalesOrdersTestCase):
    async def test_detail_uses_internal_id_and_drops_contact_data(self):
        await self.connect()
        self.fake.result = text_result({"data": detailed_order(1)})
        response = await self.http.get(DETAIL_PATH)

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {
            "id": 1001, "numero": 1, "numeroLoja": "", "data": "2026-12-02", "dataSaida": "2026-12-03",
            "dataPrevista": "0000-00-00", "totalProdutos": 12.5, "outrasDespesas": 0, "total": 10.5,
            "desconto": {"valor": 2, "unidade": "REAL"}, "frete": 0,
            "situacao": {"id": 9, "valor": 1}, "loja": {"id": 5, "unidadeNegocio": {"id": 6}},
            "itens": [{
                "codigo": "COD-1", "descricao": "Produto Fictício", "unidade": "UN",
                "quantidade": 2, "valor": 6.25, "desconto": 0,
            }],
        })
        self.assertEqual([(c["name"], c["arguments"]) for c in self.fake.calls],
                         [("getSalesOrder", {"idPedidoVenda": 1001})])

    async def test_optional_blocks_may_be_missing(self):
        await self.connect()
        self.fake.result = text_result({"data": {"id": 1001, "numero": 1}})
        body = (await self.http.get(DETAIL_PATH)).json()
        self.assertEqual((body["itens"], body["situacao"], body["loja"], body["frete"]), ([], None, None, None))

    async def test_missing_order_returns_404(self):
        await self.connect()
        # Mesmo formato observado no Bling real, com textos fictícios.
        error = json.dumps({
            "body": {"error": {"type": "RESOURCE_NOT_FOUND", "message": PROVIDER_TEXT, "description": PROVIDER_TEXT}},
            "error": True, "status": 404,
        })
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
            "listStatusModules": text_result({"data": [
                module(10, "Compras", "Pedidos de Compra"), module(20, "Vendas", "Pedidos de Venda"),
            ]}),
            "listStatusModuleTransitions": text_result({"data": [
                transition((6, "Situação A"), (9, "Situação B")),
                transition((9, "Situação B"), (500, "Situação Própria")),
            ]}),
        }
        response = await self.http.get(STATUSES_PATH)
        self.assertEqual(response.json(), {"id_modulo": 20, "situacoes": [
            {"id": 6, "nome": "Situação A"}, {"id": 9, "nome": "Situação B"}, {"id": 500, "nome": "Situação Própria"},
        ]})
        self.assertEqual([(c["name"], c["arguments"]) for c in self.fake.calls], [
            ("listStatusModules", {}), ("listStatusModuleTransitions", {"idModuloSistema": 20}),
        ])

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
    async def assert_must_reconnect(self) -> None:
        response = await self.query()
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("POST /auth/bling/connect", response.json()["detail"])
        self.browser.assert_not_awaited()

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
        bling_mcp._provider.context.token_expiry_time = time.time() - 1
        self.assertEqual((await self.query()).status_code, 200)
        self.assertEqual(self.fake.token_requests[-1]["grant_type"], "refresh_token")
        self.browser.assert_not_awaited()

    async def test_query_while_connecting_does_not_wait_for_login(self):
        await self.http.post("/auth/bling/connect")
        await self.authorization_url()
        response = await asyncio.wait_for(self.query(), 2)
        self.assertEqual(response.status_code, 409)
        bling_mcp._task.cancel()
        await asyncio.gather(bling_mcp._task, return_exceptions=True)

    async def test_write_tools_are_blocked(self):
        await self.connect()
        for name in ("createSalesOrder", "updateSalesOrderStatus", "manageSalesOrderStock", "generateSalesOrderNfe"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                await bling_mcp.call_read_tool(name, {})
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
