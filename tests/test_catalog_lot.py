"""O lote do catálogo: só os produtos pedidos, só os campos da base, e nada sem a autorização. Produtos inventados."""

import json
import tempfile
import unittest
import uuid
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

from test_erp_reading import Mcp

from app.bling_mcp import READ_TOOLS
from app.config import BlingSettings
from app.tool_response import UnexpectedToolResponse
from ops import catalog_lot
from ops.server import OpsError

NOW = datetime(2026, 12, 30, tzinfo=UTC)
CATEGORIES = {"data": [{"id": 7, "descricao": "Bombas"}], "_meta": {"has_more": False}}


def listed(*codes: str, more: bool = False) -> dict:
    rows = [{"id": number, "codigo": code, "preco": 99.9} for number, code in enumerate(codes, 1)]
    return {"data": rows, "_meta": {"has_more": more}}


def product(number: int, code: str, **changes) -> dict:
    whole = {
        "id": number, "codigo": code, "nome": f"Bomba fictícia {number}", "situacao": "A", "marca": "Syn Alfa",
        "preco": 99.9, "categoria": {"id": 7}, "gtin": "", "tributacao": {"ncm": "8413.70.90", "origem": 0},
        "estoque": {"saldoVirtualTotal": 31}, "observacoes": "texto interno",
        "fornecedor": {"codigo": "F-1", "precoCusto": 55.5, "contato": {"nome": "Fornecedor Fictício"}},
    }  # fmt: skip
    return {"data": whole | changes}


class LotTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_what_the_base_accepts_is_kept(self):
        bling = Mcp(listed("0012-A", "0013-B"), CATEGORIES, product(1, "0012-A"), product(2, "0013-B", marca=None))
        lot, counted = await catalog_lot.take(bling, ["0012-A", "0013-B", "0014-C"])
        self.assertEqual(
            lot[0],
            {
                "bling_product_id": "1", "sku": "0012-A", "titulo_higienizado": "Bomba fictícia 1", "marca": "Syn Alfa",
                "categoria_comercial": "Bombas", "ncm": "8413.70.90", "situacao": "ativo",
            },
        )  # fmt: skip
        self.assertEqual(counted, {"não encontrado": 1, "sem marca": 1})
        written = catalog_lot.document(lot, "empresa", "loja1", NOW)
        for private in ("99.9", "55.5", "31", "Fornecedor", "F-1", "texto interno"):
            self.assertNotIn(private, written)
        whole = json.loads(written)
        self.assertEqual((whole["schema"], whole["unit"]), ("teseu-kb/bling-catalog@2", "loja1"))
        name, sent = bling.asked[0]
        self.assertEqual((name, sent["codigos"]), ("listProducts", ["0012-A", "0013-B", "0014-C"]))
        self.assertEqual({name for name, _ in bling.asked}, {"listProducts", "listProductCategories", "getProduct"})

    async def test_a_product_that_cannot_be_named_is_counted_and_left_out(self):
        bling = Mcp(listed("1", "2"), CATEGORIES, product(1, "1", nome=" "), product(2, "2", situacao="E"))
        lot, counted = await catalog_lot.take(bling, ["1", "2"])
        self.assertEqual((lot, counted), ([], {"sem nome, código ou situação": 2}))

    async def test_a_filter_that_was_ignored_stops_everything(self):
        with self.assertRaisesRegex(OpsError, "só os produtos pedidos"):
            await catalog_lot.take(Mcp(listed("1", "9")), ["1"])
        with self.assertRaisesRegex(OpsError, "só os produtos pedidos"):
            await catalog_lot.take(Mcp(listed("1", more=True), listed("1", more=True)), ["1"])
        with self.assertRaises(UnexpectedToolResponse):
            await catalog_lot.take(Mcp(listed("1"), CATEGORIES, product(5, "1")), ["1"])

    async def test_nothing_is_asked_while_the_catalogue_is_off(self):
        bling = Mcp()
        bling.tools = READ_TOOLS
        with self.assertRaisesRegex(OpsError, "não está ligado"):
            await catalog_lot.take(bling, ["1"])
        self.assertEqual(bling.asked, [])
        with (
            patch.object(catalog_lot, "load_access_settings"),
            patch.object(catalog_lot, "load_bling_settings", return_value=BlingSettings(_env_file=None)),
            patch.object(catalog_lot, "Database", side_effect=AssertionError("abriu o banco")),
            self.assertRaisesRegex(OpsError, "Fechado"),
        ):
            await catalog_lot.read(uuid.uuid4(), ["1"])


class CommandTests(unittest.TestCase):
    def setUp(self):
        made = tempfile.TemporaryDirectory()
        self.addCleanup(made.cleanup)
        self.folder = Path(made.name)
        self.codes, self.to = self.folder / "codigos.txt", self.folder / "catalogo.json"
        self.codes.write_text("0012-A\n\n0012-A\n0013-B\n", "utf-8")

    def run_it(self, answer) -> str:
        out, wrong = StringIO(), StringIO()
        arguments = ["--company", str(uuid.uuid4()), "--codes", str(self.codes), "--labels", "empresa", "loja1"]
        self.read = AsyncMock(side_effect=answer)
        with patch.object(catalog_lot, "read", self.read), redirect_stdout(out), redirect_stderr(wrong):
            try:
                catalog_lot.main([*arguments, "--to", str(self.to)])
            except SystemExit as exc:
                return str(exc)
        return out.getvalue()

    def test_the_file_is_written_once_and_outside_a_repository(self):
        self.assertIn("1 produtos gravados. sem marca: 1", self.run_it([([{"sku": "0012-A"}], {"sem marca": 1})]))
        self.assertEqual(self.read.await_args.args[1], ["0012-A", "0013-B"])  # os zeros ficam, e a repetição não
        self.assertEqual(json.loads(self.to.read_text("utf-8"))["products"], [{"sku": "0012-A"}])
        self.assertIn("e o arquivo, não", self.run_it([]))
        self.to.unlink()
        (self.folder / ".git").mkdir()
        self.assertIn("repositório", self.run_it([]))

    def test_the_lot_is_small_and_a_refusal_writes_nothing(self):
        said = self.run_it(OpsError("Fechado"))
        self.assertEqual((said, self.to.exists()), ("Fechado", False))
        self.codes.write_text("\n".join(map(str, range(31))), "utf-8")
        self.assertIn("de 1 a 30", self.run_it([]))


if __name__ == "__main__":
    unittest.main()
