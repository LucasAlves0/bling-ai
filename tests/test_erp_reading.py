"""O leitor do Bling: o que sai, o que volta e o que nunca aparece. As respostas são inventadas."""

import json
import unittest
import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx2
from mcp_types import CallToolResult, Tool

from app.access.context import Identity
from app.access.permissions import Permission
from app.bling_mcp import READ_TOOLS, BlingConnections
from app.config import BlingSettings
from app.erp import coverage, reader
from app.erp.coverage import LEFT_OUT, PROVEN, TOOLS, Data, operations, sample, tools_of
from app.erp.reader import ErpReader, NotAvailable
from app.erp.rest import MOST_BYTES, BlingRest
from app.integrations.catalog import USES, read_catalog
from app.integrations.resilience import BlingForbidden, BlingLimited, BlingUnavailable
from app.mcp_auth import AuthorizationRequired
from app.products.bling_sold import MOST_ORDERS, BlingSold
from app.sales_service import QueryFailed
from app.tool_response import ResourceNotFound, ToolCallFailed, UnexpectedToolResponse, read_amount

WHO = Identity(uuid.uuid4(), uuid.uuid4())
PRIVATE = "Nome Fictício Particular"


class Mcp:
    """Uma sessão que aceita tudo, para o leitor ser o que se testa."""

    has_rest = True

    def __init__(self, *pages: Any) -> None:
        self.pages = list(pages)
        self.asked: list[tuple[str, dict[str, Any]]] = []
        self.tools = READ_TOOLS | tools_of(Data)

    async def call_read_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        self.asked.append((name, arguments))
        return CallToolResult(content=[], structured_content=self.pages.pop(0) if self.pages else {"data": []})

    async def call_rest(self, path: str, arguments: dict[str, Any]) -> Any:
        self.asked.append((path, arguments))
        return self.pages.pop(0) if self.pages else {"data": []}


def filled(path: str, one: bool) -> dict[str, Any]:
    """Uma resposta com todos os campos do contrato, cada um com o próprio nome como valor."""
    whole: dict[str, Any] = {}
    for name in operations()[path].fields:
        steps = name.removeprefix("data[].").removeprefix("data.").split(".")
        at = whole
        for step in steps[:-1]:
            key = step.removesuffix("[]")
            inner = at.setdefault(key, [{}] if step.endswith("[]") else {})
            if not isinstance(inner, dict | list):
                break
            at = inner[0] if isinstance(inner, list) else inner
        else:
            at.setdefault(steps[-1].removesuffix("[]"), f"valor de {name}")
    return {"data": whole if one else [whole]}


class CoverageTests(unittest.TestCase):
    def test_the_published_matrix_is_the_one_of_the_code(self) -> None:
        self.assertEqual(coverage.DOCUMENT.read_text(encoding="utf-8"), coverage.matrix())

    def test_the_operations_said_to_be_in_use_are_the_ones_the_code_calls(self) -> None:
        sources = "".join(
            Path("app", name).read_text(encoding="utf-8")
            for name in ("assistant/erp_answers.py", "products/bling_sold.py")
        )
        self.assertEqual({path for path in operations() if f'"{path}"' in sources}, coverage.ANSWERED)

    def test_every_operation_is_classified_and_every_tool_exists(self) -> None:
        self.assertEqual(len(operations()), 106)
        self.assertEqual(len(TOOLS), 29)
        self.assertLessEqual({*TOOLS.values(), *LEFT_OUT}, operations().keys())
        self.assertEqual(LEFT_OUT.keys(), coverage.WHY_OUT.keys())  # nenhuma fica fora sem a decisão por extenso
        self.assertEqual(PROVEN, READ_TOOLS)
        self.assertTrue(all(one.startswith(("get", "list")) for one in TOOLS))
        with self.assertRaisesRegex(RuntimeError, "sem tipo de dado"):
            coverage._data("/novidade")

    def test_the_contract_file_came_from_the_published_document(self) -> None:
        kept = json.loads(coverage.OPERATIONS_FILE.read_text(encoding="utf-8"))
        self.assertRegex(kept["sha256"], r"^[0-9a-f]{64}$")

    def test_a_field_that_identifies_someone_is_never_read(self) -> None:
        never = (
            "numeroDocumento", "cnpj", "celular", "telefone", "email", "cep", "senha", "chaveAcesso", "linkDanfe",
            "observacoes", "observacoesInternas", "xml", "rg", "ie", "dataNascimento", "linkBoleto",
            "codigoRastreamento",
        )  # fmt: skip
        for path, one in operations().items():
            for name in one.readable(Permission):
                self.assertNotIn(name.rsplit(".", 1)[-1].removesuffix("[]"), never, f"{path} {name}")
                self.assertNotIn("endereco", name.split("."), path)

    def test_costs_commissions_and_names_have_their_own_permission(self) -> None:
        product, order = operations()["/produtos"], operations()["/pedidos/vendas/{idPedidoVenda}"]
        self.assertIs(product.field_needs("data[].precoCusto"), Permission.VIEW_COSTS)
        self.assertIs(order.field_needs("data.itens[].comissao.valor"), Permission.VIEW_COMMISSIONS)
        self.assertIs(order.field_needs("data.contato.nome"), Permission.VIEW_CUSTOMERS)
        self.assertIs(order.field_needs("data.taxas.custoFrete"), Permission.VIEW_COSTS)
        self.assertIs(order.field_needs("data.taxas.taxaComissao"), Permission.VIEW_COMMISSIONS)
        invoice = operations()["/nfe/{idNotaFiscal}"]
        for name in invoice.readable(Permission):
            if name.rsplit(".", 1)[-1].startswith("valor"):
                self.assertIs(invoice.field_needs(name), Permission.VIEW_COSTS, name)
        self.assertIsNone(product.field_needs("data[].nome"))
        self.assertIs(product.field_needs("data[].campoNovo"), False)
        self.assertIs(operations()["/contatos"].field_needs("data[].nome"), Permission.VIEW_CUSTOMERS)


class SwitchTests(unittest.TestCase):
    def test_nothing_is_on_by_default(self) -> None:
        settings = BlingSettings(_env_file=None)
        self.assertEqual(settings.reads, frozenset())
        hub = BlingConnections(settings, AsyncMock())
        self.assertEqual((hub.more, hub.rest), ({}, None))
        self.assertEqual(USES.keys(), READ_TOOLS)

    def test_a_kind_of_data_turns_on_only_its_tools(self) -> None:
        settings = BlingSettings(_env_file=None, reads="fiscal, financeiro")
        self.assertEqual(settings.reads, {Data.FISCAL, Data.FINANCE})
        more = BlingConnections(settings, AsyncMock()).more
        self.assertEqual(
            more.keys(),
            {"listNfes", "getNfe", "listNfces", "listAccountPayables", "listAccountReceivables",
             "getAccountReceivableBoletos", "getBordero"},
        )  # fmt: skip
        self.assertEqual(more["getNfe"], {"idNotaFiscal": 1})
        with self.assertRaises(ValueError):
            BlingSettings(_env_file=None, reads="tudo")

    def test_a_missing_contract_of_a_prepared_tool_is_noticed(self) -> None:
        schema = {"type": "object", "properties": {"pagina": {}, "limite": {}}}
        tools = [Tool(name="listDeposits", input_schema=schema)]
        plain, more = read_catalog(tools), read_catalog(tools, {"listWarehouses": sample("listWarehouses")})
        self.assertNotIn("listWarehouses", plain.broken)
        self.assertIn("listWarehouses", more.broken)


class ReaderTests(unittest.IsolatedAsyncioTestCase):
    async def test_every_operation_is_read_and_only_shows_what_is_allowed(self) -> None:
        """Um simulador por operação: 99 das 106. As outras sete são recusadas."""
        read = 0
        for path, one in operations().items():
            sent = {
                name: [1] if "[]" in kind else 1 if "integer" in kind else "x"
                for name, kind in one.parameters.items()
                if kind.endswith("!")
            }
            bling = Mcp(filled(path, one.one))
            with self.subTest(path):
                if one.left_out:
                    with self.assertRaisesRegex(ValueError, "não permitida"):
                        await ErpReader(Permission).every(bling, path, **sent)
                    self.assertEqual(bling.asked, [])
                    continue
                every = ErpReader(Permission)
                if one.one and one.fields:
                    answer = bling.pages[0]["data"]
                    placed = [name for name, kind in one.parameters.items() if kind.startswith("/")]
                    if len(placed) == 1 and "id" in answer:
                        answer["id"] = sent[placed[0]]
                    shown = json.dumps(await every.one(bling, path, **sent), ensure_ascii=False)
                else:
                    if "situacao" in sent:
                        bling.pages[0]["data"][0]["situacao"] = sent["situacao"]
                    shown = json.dumps((await every.every(bling, path, **sent)).rows, ensure_ascii=False)
                for name in one.fields:
                    if one.field_needs(name) is False:
                        self.assertNotIn(f'"valor de {name}"', shown)
                name, arguments = bling.asked[0]
                self.assertEqual(name, one.tool or path)
                self.assertLessEqual(arguments.keys(), one.parameters.keys())
                read += 1
        self.assertEqual(read, 99)

    async def test_without_a_permission_the_field_does_not_come(self) -> None:
        row = {"id": 1, "nome": "Peça", "preco": 10, "precoCusto": 7.77}
        for may, shown in (((), {"id": 1, "nome": "Peça", "preco": 10}), ([Permission.VIEW_COSTS], row)):
            found = await ErpReader(may).every(Mcp({"data": [row], "_meta": {"has_more": False}}), "/produtos")
            self.assertEqual(found.rows, (shown,))

    async def test_only_an_empty_page_or_the_notice_ends_a_list(self) -> None:
        one, two = {"data": [{"id": 1}]}, {"data": [{"id": 2}]}
        bling = Mcp(one, two, one, {"data": []}, two)
        found = await ErpReader(()).every(bling, "/depositos")
        self.assertEqual(([row["id"] for row in found.rows], found.gap), ([1, 2], None))
        self.assertEqual([one["pagina"] for _, one in bling.asked], [1, 2, 1, 3, 2])  # e a anterior de novo
        for pages, why in (
            ([one, one, one], "mudou"),
            ([one, two, two], "mudou"),
            ([{"data": [], "_meta": {"has_more": True}}], "veio vazia"),
            ([{"data": [{"id": number}]} for number in (1, 2, 1, 3, 2)], "Há mais"),
        ):
            with self.subTest(why):
                self.assertIn(why, (await ErpReader(()).every(Mcp(*pages), "/depositos", 3)).gap)

    async def test_a_list_that_shrinks_while_it_is_read_is_not_whole(self) -> None:
        """A conta 5 é paga entre as páginas: a 101 passa para a primeira, e ninguém a vê."""
        kept: list[int] = []

        class Shrinks(Mcp):
            async def call_read_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
                start = (arguments["pagina"] - 1) * 100
                rows = [{"id": one} for one in kept[start : start + 100]]
                body = {"data": rows} | ({"_meta": {"has_more": len(kept) > start + 100}} if self.tells else {})
                if self.leaves and 5 in kept:
                    kept.remove(5)
                return CallToolResult(content=[], structured_content=body)

        for tells in (True, False):
            for many in (150, 250, 420):
                for leaves in (False, True):
                    kept[:] = range(1, many + 1)
                    bling = Shrinks()
                    bling.leaves, bling.tells = leaves, tells
                    found = await ErpReader(()).every(bling, "/depositos")
                    with self.subTest(many, tells=tells, leaves=leaves):
                        self.assertEqual(found.gap, reader.CHANGED if leaves else None)
                        self.assertTrue(leaves or len(found.rows) == many)

    async def test_a_state_that_does_not_come_or_comes_otherwise_is_refused(self) -> None:
        """Quem separa por situação perderia estes registros e diria “0 contas recebidas”."""
        for path, given, state in (
            ("/contas/receber", {"situacoes": [2, 3]}, "2"), ("/contas/receber", {"situacoes": [2, 3]}, None),
            ("/contas/pagar", {"situacao": 1}, "1"), ("/propostas-comerciais", {"situacao": "Aprovado"}, 1),
        ):  # fmt: skip
            row = {"id": 1} | ({} if state is None else {"situacao": state})
            with self.subTest(path, state=state), self.assertRaises(UnexpectedToolResponse):
                await ErpReader(()).every(Mcp({"data": [row]}), path, **given)

    async def test_a_period_that_no_record_proves_is_told(self) -> None:
        span = {"dataEmissaoInicial": "2026-11-01", "dataEmissaoFinal": "2026-11-30"}
        for path, given, row, unproven in (
            ("/contas/pagar", span, {}, True), ("/contas/pagar", span, {"dataEmissao": "2026-11-02"}, False),
            ("/contratos", {"dataCriacaoInicio": "2026-11-01", "dataCriacaoFinal": "2026-11-30"}, {}, True),
            ("/depositos", {}, {}, False),
        ):  # fmt: skip
            pages = {"data": [{"id": 1} | row], "_meta": {"has_more": False}}
            with self.subTest(path, row=row):
                self.assertEqual((await ErpReader(()).every(Mcp(pages), path, **given)).unproven, unproven)

    def test_a_free_text_of_the_shop_is_never_read(self) -> None:
        found = [(one, name) for one in operations().values() for name in one.fields if "camposCustomizados" in name]
        self.assertTrue(found)
        for one, name in found:
            if name.endswith(".valor"):
                self.assertIs(one.field_needs(name), False, name)

    async def test_a_strange_answer_is_refused(self) -> None:
        listed = ErpReader(())
        self.assertEqual((await listed.every(Mcp({"data": None}), "/depositos")).rows, ())
        for wrong in ({}, {"message": "erro interno"}, {"data": "x"}, {"data": [1]}, {"data": {"id": 1}}):
            with self.subTest(wrong), self.assertRaises(UnexpectedToolResponse):
                await listed.every(Mcp(wrong), "/depositos")
        for wrong in ([], {"error": "x"}):
            with self.subTest(wrong), self.assertRaises(UnexpectedToolResponse):
                await listed.every(Mcp(wrong), "/vendedores")
        with self.assertRaises(UnexpectedToolResponse):
            await listed.one(Mcp({"id": 1, "message": "erro"}), "/depositos/{idDeposito}", idDeposito=1)
        one = "/depositos/{idDeposito}"
        with self.assertRaises(ResourceNotFound):
            await listed.one(Mcp({"data": {}}), one, idDeposito=1)
        for wrong in ({"data": [{"id": 1}]}, {"data": {"id": 2}}):
            with self.subTest(wrong), self.assertRaises(UnexpectedToolResponse):
                await listed.one(Mcp(wrong), one, idDeposito=1)

    async def test_what_is_wrong_never_leaves(self) -> None:
        bling, listed = Mcp(), ErpReader(())
        for path, given in (
            ("/depositos", {"apagar": 1}), ("/depositos/{idDeposito}", {}),
            ("/depositos/{idDeposito}", {"idDeposito": -1}),
            ("/depositos/{idDeposito}", {"idDeposito": True}), ("/depositos/{idDeposito}", {"idDeposito": "1/../2"}),
            ("/contas/receber", {"situacoes": []}), ("/contas/receber", {"situacoes": list(range(101))}),
            ("/contas/receber", {"dataInicial": "ontem"}), ("/contatos", {"pesquisa": " "}),
            ("/contatos", {"pesquisa": "a\u202eb"}), ("/logisticas", {"logisticasReversas": 1}), ("/inventada", {}),
        ):  # fmt: skip
            with self.subTest(given), self.assertRaises(ValueError):
                await listed.every(bling, path, **given)
        for start, end in (("2026-02-01", "2026-01-01"), ("2024-01-01", "2026-01-01")):
            with self.assertRaises(QueryFailed):
                await listed.every(bling, "/contas/receber", dataInicial=start, dataFinal=end)
        self.assertEqual(bling.asked, [])

    async def test_what_is_not_on_is_not_asked(self) -> None:
        bling = Mcp()
        bling.tools, bling.has_rest = READ_TOOLS, False
        for path, text in (("/nfe", reader.NOT_ON), ("/vendedores", reader.NO_REST)):
            with self.assertRaises(NotAvailable) as raised:
                await ErpReader(()).every(bling, path)
            self.assertEqual(raised.exception.shown, text)
        self.assertEqual(bling.asked, [])

    async def test_text_and_numbers_come_clean(self) -> None:
        row = {"id": 10**15, "descricao": f"a\u202eb{'c' * 600}", "situacao": float("inf"), "padrao": True}
        found = await ErpReader(()).every(Mcp({"data": [row], "_meta": {"has_more": False}}), "/depositos")
        self.assertEqual(found.rows, ({"id": None, "descricao": f"ab{'c' * 498}", "situacao": None, "padrao": True},))

    def test_an_absurd_number_is_refused_before_any_calculation(self) -> None:
        for wrong in ("1E-999999", "1E+9999999", "NaN", "Infinity", "dez", True, [1], "1000000000001"):
            with self.subTest(wrong), self.assertRaises(UnexpectedToolResponse):
                read_amount(wrong, "valor")
        self.assertEqual((read_amount(0.1, "valor"), read_amount(None, "valor")), (Decimal("0.1"), None))
        self.assertEqual(
            read_amount(5.551115123125783e-17, "saldo"), Decimal("5.551115123125783E-17")
        )  # 0,1 + 0,2 − 0,3


class RestTests(unittest.IsolatedAsyncioTestCase):
    def rest(self, answer) -> BlingRest:
        self.requests: list[httpx2.Request] = []

        def handle(request: httpx2.Request) -> httpx2.Response:
            self.requests.append(request)
            return answer

        return BlingRest(AsyncMock(return_value="segredo-ficticio"), httpx2.MockTransport(handle))

    async def test_only_a_get_to_the_bling_with_the_documented_names(self) -> None:
        rest = self.rest(httpx2.Response(200, json={"data": []}))
        await rest.get(WHO, "/caixas", {"idsCategorias": [1, 2], "dataInicial": "2026-12-01"})
        await rest.get(WHO, "/vendedores/{idVendedor}", {"idVendedor": "../usuarios"})
        for elsewhere in ("", ".", ".."):
            with self.assertRaises(ValueError):
                await rest.get(WHO, "/vendedores/{idVendedor}", {"idVendedor": elsewhere})
        first, second = self.requests
        self.assertEqual((first.method, first.url.host, first.url.scheme), ("GET", "api.bling.com.br", "https"))
        self.assertEqual(first.url.params.get_list("idsCategorias[]"), ["1", "2"])
        self.assertIn(b"/vendedores/..%2Fusuarios", second.url.raw_path)
        for path, given in (("/usuarios/verificar-hash", {}), ("/inventada", {}), ("/caixas", {"apagar": 1})):
            with self.assertRaises(ValueError):
                await rest.get(WHO, path, given)
        self.assertEqual(len(self.requests), 2)

    async def test_each_refusal_has_its_own_error_and_never_the_body(self) -> None:
        for status, error in (
            (401, AuthorizationRequired), (403, BlingForbidden), (404, ResourceNotFound), (429, BlingLimited),
            (503, BlingUnavailable), (400, ToolCallFailed), (302, UnexpectedToolResponse),
        ):  # fmt: skip
            answer = httpx2.Response(status, text=PRIVATE, headers={"location": "http://127.0.0.1/"})
            with self.subTest(status), self.assertRaises(error) as raised:
                await self.rest(answer).get(WHO, "/caixas", {})
            self.assertNotIn(PRIVATE, repr(raised.exception))
            self.assertEqual(len(self.requests), 1)

    async def test_a_body_that_is_too_big_or_is_not_json_is_refused(self) -> None:
        for body in (b"x" * (MOST_BYTES + 1), b"<html>"):
            with self.assertRaises(UnexpectedToolResponse):
                await self.rest(httpx2.Response(200, content=body)).get(WHO, "/caixas", {})


class SoldTests(unittest.IsolatedAsyncioTestCase):
    def order(self, **more: Any) -> dict[str, Any]:
        item = {"id": 5, "codigo": "0012", "descricao": "Peça", "quantidade": 2, "valor": 9.95, "produto": {"id": 77}}
        whole = {"id": 1, "data": "2026-12-02", "situacao": {"id": 9}, "itens": [item], "contato": {"nome": PRIVATE}}
        return whole | more

    async def read(self, order: dict[str, Any], more: bool | None = False) -> Any:
        listed = {"data": [{"id": 1}]} | ({} if more is None else {"_meta": {"has_more": more}})
        # Sem o aviso, só uma página vazia encerra a lista, e a anterior é conferida.
        self.bling = Mcp(listed, *([{"data": []}, listed] if more is None else []), {"data": order})
        day = date(2026, 12, 2)
        return await BlingSold().sold(self.bling, day, day, 1)

    async def test_each_order_is_opened_for_its_items(self) -> None:
        page = await self.read(self.order())
        (line,) = page.lines
        self.assertEqual((line.product_id, line.code, line.quantity, line.amount), ("77", "0012", 2, Decimal("19.90")))
        self.assertFalse(page.more)
        self.assertEqual([name for name, _ in self.bling.asked], ["listSalesOrders", "getSalesOrder"])
        self.assertNotIn(PRIVATE, repr(page))
        page = await self.read(self.order(), None)
        self.assertEqual((len(page.lines), page.more), (1, False))

    async def test_an_order_beyond_a_page_that_does_not_say_there_is_more_is_not_lost(self) -> None:
        day, orders = date(2026, 12, 2), [{"id": number} for number in range(1, 36)]
        first, second, end = ({"data": orders[:30]}, {"data": orders[30:]}, {"data": []})
        opened = [{"data": self.order(id=number)} for number in range(1, 36)]
        page = await BlingSold().sold(Mcp(first, second, first, end, second, *opened), day, day, 1)
        self.assertEqual(len({line.order_id for line in page.lines}), 35)
        with self.assertRaisesRegex(QueryFailed, "mudaram durante a leitura"):
            await BlingSold().sold(Mcp(first, second, end), day, day, 1)
        short = [{"data": orders[start : start + 10]} for start in (0, 10, 20)]
        with self.assertRaisesRegex(QueryFailed, "não veio inteira"):  # 30 pedidos: ninguém contou mais de 40
            await BlingSold().sold(Mcp(short[0], short[1], short[0], short[2], short[1]), day, day, 1)

    async def test_a_period_that_does_not_fit_is_refused_before_any_order_is_opened(self) -> None:
        day = date(2026, 12, 2)
        for pages in (
            [{"data": [{"id": number} for number in range(1, MOST_ORDERS + 2)], "_meta": {"has_more": False}}],
            [{"data": [{"id": number}], "_meta": {"has_more": True}} for number in (1, 2, 1, 3, 2)],
        ):
            bling = Mcp(*pages)
            with self.assertRaisesRegex(QueryFailed, "Escolha um período menor"):
                await BlingSold().sold(bling, day, day, 1)
            self.assertEqual({name for name, _ in bling.asked}, {"listSalesOrders"})

    async def test_a_discount_leaves_the_amount_unknown(self) -> None:
        item = self.order()["itens"][0]
        for more in (
            {"desconto": {"valor": 1}}, {"itens": [item | {"desconto": 5}]}, {"itens": [item | {"valor": None}]},
        ):  # fmt: skip
            with self.subTest(more):
                self.assertIsNone((await self.read(self.order(**more))).lines[0].amount)

    async def test_an_order_that_cannot_be_read_stops_the_sum(self) -> None:
        item = self.order()["itens"][0]
        for more in (
            {"data": None}, {"situacao": {}}, {"itens": None}, {"itens": [item | {"id": None}]}, {"id": 2},
            {"itens": [item | {"quantidade": None}]},
        ):  # fmt: skip
            with self.subTest(more), self.assertRaises(QueryFailed):
                await self.read(self.order(**more))


class DocumentTests(unittest.TestCase):
    def test_the_contract_is_read_from_the_public_file_format(self) -> None:
        from ops.bling_operations import read

        found = read(json.dumps({
            "paths": {
                "/a/{id}": {
                    "get": {
                        "tags": ["A"],
                        "parameters": [{"$ref": "#/components/parameters/id"},
                                       {"name": "x[]", "in": "query", "schema": {"type": "array"}}],
                        "responses": {"200": {"content": {"application/json": {"schema": {"allOf": [
                            {"properties": {"data": {"type": "array", "items": {"$ref": "#/components/schemas/A"}}}},
                        ]}}}}},
                    },
                },
                "/b": {"post": {}},
            },
            "components": {
                "parameters": {"id": {"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}},
                "schemas": {"A": {"properties": {"id": {"type": "integer"},
                                                 "pai": {"$ref": "#/components/schemas/A"}}}},
            },
        }).encode())  # fmt: skip
        self.assertEqual(
            found["operations"],
            [{"path": "/a/{id}", "module": "A", "parameters": {"x": "string[]", "id": "/integer!"},
              "fields": ["data[].id", "data[].pai"]}],
        )  # fmt: skip


if __name__ == "__main__":
    unittest.main()
