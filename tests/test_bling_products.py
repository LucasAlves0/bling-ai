"""A fonte de produtos do Bling, preparada e desligada. As respostas são escritas à mão, no formato documentado."""

import unittest
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from mcp_types import CallToolResult

from app.bling_mcp import READ_TOOLS, BlingReading
from app.integrations.catalog import USES
from app.products.bling import PROPOSED, BlingProducts, Category, SupplierCode
from app.products.service import available_in
from app.products.source import ProductSource, SearchBy
from app.tool_response import UnexpectedToolResponse

# Um item como o da documentação pública, com o custo que nunca pode sair daqui.
PIECE: dict[str, Any] = {
    "id": 11, "idProdutoPai": 0, "nome": "Borracha fictícia", "codigo": "0012", "preco": 19.9, "precoCusto": 7.77,
    "estoque": {"saldoVirtualTotal": 3}, "tipo": "P", "situacao": "A", "formato": "S", "descricaoCurta": "",
}  # fmt: skip


class Answers:
    """Responde no lugar do Bling e guarda o que foi pedido."""

    def __init__(self, *pages: Any, more: bool | None = None) -> None:
        self.pages, self.more = list(pages), more
        self.asked: list[tuple[str, dict[str, Any]]] = []

    async def call_read_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        self.asked.append((name, arguments))
        body: dict[str, Any] = {"data": self.pages.pop(0)}
        if self.more is not None:
            body["_meta"] = {"has_more": self.more}
        return CallToolResult(content=[], structured_content=body)


def stock(product: int, virtual: Any, physical: Any = None) -> dict[str, Any]:
    return {"produto": {"id": product, "codigo": "x"}, "saldoFisicoTotal": physical, "saldoVirtualTotal": virtual}


class SwitchedOffTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_tool_can_be_called(self) -> None:
        self.assertFalse(PROPOSED.keys() & READ_TOOLS)
        self.assertFalse(PROPOSED.keys() & USES.keys())
        reading = object.__new__(BlingReading)  # nada além do que está ligado: a recusa vem antes de qualquer uso
        reading._connection = SimpleNamespace(more={}, rest=None)
        with self.assertRaisesRegex(ValueError, "não permitida"):
            await reading.call_rest("/caixas", {})
        source: ProductSource = BlingProducts()
        for call in (
            source.search(reading, SearchBy.CODE, "0012", 1, 10), source.by_ids(reading, ["1"]),
            source.deposits(reading), source.balances(reading, ["1"], ["2"]),
            BlingProducts().categories(reading), BlingProducts().supplier_codes(reading, "1"),
        ):  # fmt: skip
            with self.assertRaisesRegex(ValueError, "não permitida"):
                await call

    async def test_only_the_proposed_arguments_are_sent(self) -> None:
        bling = Answers(*[[]] * 8, more=False)
        source = BlingProducts()
        for by in SearchBy:
            await source.search(bling, by, "12", 1, 10)
        await source.by_ids(bling, ["1"])
        await source.deposits(bling)
        await source.balances(bling, ["1"], ["2"])
        await source.categories(bling)
        await source.supplier_codes(bling, "1")
        for name, arguments in bling.asked:
            extra = {"idsProdutos", "codigos"} if name == "listProducts" else set()
            self.assertLessEqual(arguments.keys(), PROPOSED[name].keys() | extra, name)
        # Sem `criterio`, só viriam os últimos incluídos. Cada busca manda exatamente isto.
        first = {"pagina": 1, "limite": 10, "criterio": 5}
        self.assertCountEqual(
            [arguments for name, arguments in bling.asked if name == "listProducts"],
            [
                first | {"idsProdutos": [12]}, first | {"codigos": ["12"]}, first | {"nome": "12"},
                {"pagina": 1, "limite": 100, "criterio": 5, "idsProdutos": [1]},
            ],
        )  # fmt: skip


class ProductTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_product_keeps_its_code_and_never_its_cost(self) -> None:
        bling = Answers([PIECE, PIECE | {"id": 12, "preco": 0, "situacao": "I"}, PIECE | {"id": 13, "situacao": "E"}])
        page = await BlingProducts().search(bling, SearchBy.CODE, "0012", 1, 3)
        self.assertEqual(
            [(one.id, one.code, one.active) for one in page.products], [("11", "0012", True), ("12", "0012", False)]
        )
        self.assertEqual(page.products[0].price.amount, Decimal("19.9"))
        self.assertIsNone(page.products[1].price)
        self.assertNotIn("7.77", repr(page))
        self.assertTrue(page.more)  # uma página cheia, sem aviso, pode não ser a última
        self.assertEqual(
            bling.asked, [("listProducts", {"pagina": 1, "limite": 3, "criterio": 5, "codigos": ["0012"]})]
        )

    async def test_what_is_not_an_identity_is_not_asked(self) -> None:
        bling = Answers()
        for text in ("0012", "12a", "-1", "١٢", ""):
            self.assertEqual((await BlingProducts().search(bling, SearchBy.ID, text, 1, 10)).products, ())
        self.assertEqual(bling.asked, [])

    async def test_an_unknown_state_or_another_product_is_refused(self) -> None:
        for by, text, row in (
            (SearchBy.ID, "11", PIECE | {"id": 12}), (SearchBy.CODE, "0012", PIECE | {"situacao": "X"}),
        ):  # fmt: skip
            with self.subTest(text), self.assertRaises(UnexpectedToolResponse):
                await BlingProducts().search(Answers([row]), by, text, 1, 10)

    async def test_a_missing_product_is_only_said_when_the_answer_proves_it(self) -> None:
        async def ask(*rows: Any, more: bool | None = False) -> list[str]:
            return [one.id for one in await BlingProducts().by_ids(Answers(list(rows), more=more), ["11", "12"])]

        gone = PIECE | {"id": 12, "situacao": "E"}
        self.assertEqual((await ask(PIECE), await ask(PIECE, gone, more=True)), (["11"], ["11"]))
        for wrong in (
            ask(PIECE, PIECE | {"id": 99}), ask(PIECE, more=True), ask(more=True), ask(PIECE, more=None),
        ):  # fmt: skip
            with self.assertRaises(UnexpectedToolResponse):
                await wrong

    async def test_many_products_are_asked_in_parts(self) -> None:
        bling = Answers([], [], [], more=False)
        await BlingProducts().by_ids(bling, [str(n) for n in range(1, 251)])
        self.assertEqual([len(arguments["idsProdutos"]) for _, arguments in bling.asked], [100, 100, 50])

    async def test_a_strange_answer_is_refused(self) -> None:
        for wrong in (
            {"id": None}, {"id": True}, {"id": "11"}, {"codigo": 12}, {"preco": "dez"}, {"preco": "NaN"},
            {"preco": "1E+999999"}, {"preco": "1E-999999"}, {"situacao": {"id": 1}}, {"situacao": ["A"]},
        ):  # fmt: skip
            with self.subTest(wrong), self.assertRaises(UnexpectedToolResponse):
                await BlingProducts().search(Answers([PIECE | wrong]), SearchBy.CODE, "0012", 1, 10)


class StockTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_deposit_is_asked_by_itself(self) -> None:
        bling = Answers([stock(1, 2.5, 4)], [stock(1, -1, 0)])
        found = await BlingProducts().balances(bling, ["1"], ["10", "20"])
        self.assertEqual(
            [(one.deposit_id, one.available, one.physical, one.reserved) for one in found.rows],
            [("10", Decimal("2.5"), Decimal(4), None), ("20", Decimal(-1), Decimal(0), None)],
        )
        self.assertEqual([arguments["idDeposito"] for _, arguments in bling.asked], [10, 20])
        self.assertEqual(available_in(found, ["1"], ["10", "20"]), {"1": Decimal("1.5")})

    async def test_a_total_that_is_not_of_the_deposit_is_refused(self) -> None:
        for named in (
            {"depositos": [{"id": 10, "saldoVirtual": 5}]}, {"deposito": {"id": 10, "saldoVirtual": 5}},
            {"depositos": [{"id": 10, "saldoVirtual": 12, "saldoFisico": 1}]},
            {"depositos": [{"id": 10}], "deposito": {"id": 20}}, {"depositos": "10"},
        ):  # fmt: skip
            with self.subTest(named), self.assertRaises(UnexpectedToolResponse):
                await BlingProducts().balances(Answers([stock(1, 12, 12) | named]), ["1"], ["10"])
        same = {"depositos": [{"id": 10, "saldoVirtual": 12, "saldoFisico": 12}]}
        found = await BlingProducts().balances(Answers([stock(1, 12, 12) | same]), ["1"], ["10"])
        self.assertEqual(found.rows[0].available, 12)

    async def test_without_one_valid_deposit_there_is_no_balance(self) -> None:
        bling = Answers()
        with self.assertRaises(UnexpectedToolResponse):
            await BlingProducts().balances(bling, ["1"], ["x", "010"])
        self.assertEqual((await BlingProducts().balances(bling, ["1"], [])).rows, ())
        self.assertEqual(bling.asked, [])

    async def test_a_balance_of_another_deposit_is_refused(self) -> None:
        for named in ({"depositos": [{"id": 10}, {"id": 20}]}, {"deposito": {"id": 20}}, {"depositos": [{}]}):
            with self.subTest(named), self.assertRaises(UnexpectedToolResponse):
                await BlingProducts().balances(Answers([stock(1, 7) | named]), ["1"], ["10"])
        right = await BlingProducts().balances(Answers([stock(1, 7) | {"depositos": [{"id": 10}]}]), ["1"], ["10"])
        self.assertEqual(right.rows[0].available, 7)
        with self.assertRaises(UnexpectedToolResponse):
            await BlingProducts().balances(Answers([stock(1, 7)], more=True), ["1", "2"], ["10"])

    async def test_a_mistyped_deposit_does_not_hide_the_others(self) -> None:
        bling = Answers([stock(1, 3)])
        found = await BlingProducts().balances(bling, ["1"], ["0010", "20"])
        self.assertEqual([arguments["idDeposito"] for _, arguments in bling.asked], [20])
        self.assertEqual(available_in(found, ["1"], ["20"]), {"1": 3})
        self.assertEqual(available_in(found, ["1"], ["0010", "20"]), {"1": None})

    async def test_a_missing_balance_is_unknown_and_not_zero(self) -> None:
        found = await BlingProducts().balances(Answers([stock(1, None, 4)]), ["1", "2"], ["10"])
        self.assertEqual(available_in(found, ["1", "2"], ["10"]), {"1": None, "2": None})

    async def test_a_product_that_was_not_asked_is_refused(self) -> None:
        found = await BlingProducts().balances(Answers([stock(3, 1)]), ["1"], ["10"])
        with self.assertRaises(UnexpectedToolResponse):
            available_in(found, ["1"], ["10"])


class ListTests(unittest.IsolatedAsyncioTestCase):
    async def test_every_page_is_read(self) -> None:
        first = [{"id": n, "descricao": f"Depósito {n}"} for n in range(1, 101)]
        found = await BlingProducts().deposits(Answers(first, [{"id": 101, "descricao": None}], []))
        self.assertEqual((len(found), found[-1].name), (101, "Sem nome"))
        # Sem o aviso, uma página curta não prova que a lista acabou: a seguinte é pedida.
        short = Answers([{"id": 1, "descricao": "A"}], [{"id": 2, "descricao": "B"}], [])
        self.assertEqual(len(await BlingProducts().deposits(short)), 2)
        self.assertEqual([sent["pagina"] for _, sent in short.asked], [1, 2, 3])

    async def test_a_list_that_repeats_or_never_ends_is_refused(self) -> None:
        page = [{"id": n, "descricao": "x"} for n in range(1, 101)]
        for bling in (Answers(page, page[:1], []), Answers(*[page] * 20, more=True)):
            with self.assertRaises(UnexpectedToolResponse):
                await BlingProducts().deposits(bling)

    async def test_categories_know_what_is_above(self) -> None:
        rows = [
            {"id": 1, "descricao": "Peças", "categoriaPai": {"id": 0}},
            {"id": 2, "descricao": "Portas", "categoriaPai": {"id": 1}},
        ]
        self.assertEqual(
            await BlingProducts().categories(Answers(rows, more=False)),
            (Category("1", "Peças", None), Category("2", "Portas", "1")),
        )

    async def test_a_supplier_code_comes_without_the_cost(self) -> None:
        row = {
            "id": 5,
            "codigo": "0099-X",
            "precoCusto": 7.77,
            "precoCompra": 8.88,
            "produto": {"id": 1},
            "fornecedor": {"id": 3},
        }
        found = await BlingProducts().supplier_codes(Answers([row, row | {"id": 6, "codigo": ""}], more=False), "1")
        self.assertEqual(found, (SupplierCode("1", "0099-X"),))
        with self.assertRaises(UnexpectedToolResponse):
            await BlingProducts().supplier_codes(Answers([row], more=False), "2")
