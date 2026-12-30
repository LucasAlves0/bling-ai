"""O lote do catálogo: só os produtos pedidos, só os campos da base, e nada sem a autorização. Produtos inventados."""

import json
import tempfile
import unittest
import uuid
from contextlib import asynccontextmanager, nullcontext, redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from hashlib import sha256
from io import StringIO
from itertools import count
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from test_erp_reading import Mcp

from app.bling_mcp import READ_TOOLS
from app.config import BlingSettings
from app.tool_response import UnexpectedToolResponse
from ops import catalog_lot
from ops.server import OpsError

NOW = datetime(2026, 12, 30, tzinfo=UTC)
PLACE = catalog_lot.Place(uuid.UUID(int=1), uuid.UUID(int=2), 3, frozenset({"bling:read"}))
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
        written = catalog_lot.document(lot, PLACE, NOW).decode()
        for private in ("99.9", "55.5", "31", "Fornecedor", "F-1", "texto interno"):
            self.assertNotIn(private, written)
        whole = json.loads(written)
        self.assertEqual((whole["schema"], whole["unit"]), ("teseu-kb/bling-catalog@2", str(PLACE.unit)))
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

    async def test_the_detail_must_be_of_the_chosen_product(self):
        with self.assertRaises(UnexpectedToolResponse):
            await catalog_lot.take(Mcp(listed("1"), CATEGORIES, product(5, "1")), ["1"])
        nameless = product(1, "1")
        del nameless["data"]["id"]
        for name, detail in (
            ("outro código", product(1, "9")),
            ("sem código", product(1, None)),
            ("sem identidade", nameless),
        ):
            with self.subTest(name), self.assertRaisesRegex(OpsError, "não é o do produto escolhido"):
                await catalog_lot.take(Mcp(listed("1"), CATEGORIES, detail), ["1"])

    async def test_a_code_of_two_products_is_left_out_without_being_opened(self):
        bling = Mcp(listed("1", "2", "2"), CATEGORIES, product(1, "1"))
        lot, counted = await catalog_lot.take(bling, ["1", "2"])
        self.assertEqual([one["sku"] for one in lot], ["1"])
        self.assertEqual(counted, {"código de mais de um produto": 1})
        self.assertEqual([sent for name, sent in bling.asked if name == "getProduct"], [{"idProduto": 1}])

    async def test_a_row_without_identity_or_code_stops_everything(self):
        for row in ({"id": 1}, {"codigo": "1"}, {"id": None, "codigo": "1"}):
            with self.subTest(row), self.assertRaisesRegex(OpsError, "só os produtos pedidos"):
                await catalog_lot.take(Mcp({"data": [row], "_meta": {"has_more": False}}), ["1"])

    async def test_the_number_of_calls_has_a_ceiling(self):
        codes = [str(number) for number in range(catalog_lot.MOST)]
        many = ({"data": [{"id": page, "descricao": "x"}], "_meta": {"has_more": True}} for page in range(100, 119))
        last = {"data": [{"id": 7, "descricao": "Bombas"}], "_meta": {"has_more": False}}
        details = [product(number, code) for number, code in enumerate(codes, 1)]
        bling = Mcp(listed(*codes), *many, last, *details)
        lot, _ = await catalog_lot.take(bling, codes)
        self.assertEqual((len(lot), len(bling.asked)), (30, 51))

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
            await catalog_lot.read(PLACE.company, PLACE.unit, ["1"], "teste")


class CommandTests(unittest.TestCase):
    def setUp(self):
        made = tempfile.TemporaryDirectory()
        self.addCleanup(made.cleanup)
        self.folder = Path(made.name)
        self.codes, self.to = self.folder / "codigos.txt", self.folder / "catalogo.json"
        self.codes.write_text("0012-A\n\n0012-A\n0013-B\n", "utf-8")

    def run_it(self, answer) -> str:
        out, wrong = StringIO(), StringIO()
        arguments = ["--company", str(uuid.uuid4()), "--codes", str(self.codes), "--unit", str(uuid.uuid4())]
        self.read = AsyncMock(side_effect=answer)
        with patch.object(catalog_lot, "read", self.read), redirect_stdout(out), redirect_stderr(wrong):
            try:
                catalog_lot.main([*arguments, "--to", str(self.to)])
            except SystemExit as exc:
                return str(exc)
        return out.getvalue()

    def test_the_file_is_written_once_and_outside_a_repository(self):
        self.assertIn(
            "1 produtos gravados. sem marca: 1", self.run_it([([{"sku": "0012-A"}], {"sem marca": 1}, PLACE)])
        )
        self.assertEqual(self.read.await_args.args[2], ["0012-A", "0013-B"])  # os zeros ficam, e a repetição não
        self.assertEqual(json.loads(self.to.read_text("utf-8"))["products"], [{"sku": "0012-A"}])
        self.assertIn("e o arquivo, não", self.run_it([]))
        trail = catalog_lot.trail_of(self.to)
        told = json.loads(trail.read_text("utf-8"))
        self.assertEqual(
            (told["sha256"], told["asked"], told["kept"]), (sha256(self.to.read_bytes()).hexdigest(), 2, 1)
        )
        self.assertNotIn("0012-A", trail.read_text("utf-8"))  # a trilha não repete nenhum produto
        self.to.unlink()
        self.assertIn("e o arquivo, não", self.run_it([]))  # a trilha de um lote também não é trocada
        trail.unlink()
        (self.folder / ".git").mkdir()
        self.assertIn("repositório", self.run_it([]))

    def test_the_lot_is_small_and_a_refusal_writes_nothing(self):
        said = self.run_it(OpsError("Fechado"))
        self.assertEqual((said, self.to.exists()), ("Fechado", False))
        self.codes.write_text("\n".join(map(str, range(31))), "utf-8")
        self.assertIn("de 1 a 30", self.run_it([]))

    def test_a_file_that_appears_meanwhile_is_not_replaced(self):
        async def slow(*_):
            self.to.write_text("de outra pessoa", "utf-8")
            return [{"sku": "0012-A"}], {}, PLACE

        self.assertIn("já existe", self.run_it(slow))
        self.assertEqual(self.to.read_text("utf-8"), "de outra pessoa")
        self.assertEqual([one.name for one in self.folder.iterdir() if one.name.startswith(".")], [])

    def test_a_failure_while_writing_leaves_no_half_file(self):
        for broken in ("fsync", "link"):
            with self.subTest(broken), patch.object(catalog_lot.os, broken, side_effect=OSError):
                self.assertIn("Não foi possível gravar", self.run_it([([], {}, PLACE)]))
                self.assertEqual([one.name for one in self.folder.iterdir()], ["codigos.txt"])


class PlaceTests(unittest.IsolatedAsyncioTestCase):
    """A unidade vem do banco. Aqui ele é inventado; a consulta de verdade está nos testes de integração."""

    def test_only_the_accepted_scopes_serve(self):
        read = frozenset({"bling:read", "offline_access"})
        for scopes, fits in ((["bling:read"], True), (["bling:read", "bling:write"], False), ([], False)):
            answer = Mock(**{"execute.return_value.fetchone.return_value": (3, scopes)})
            with self.subTest(scopes):
                if fits:
                    self.assertEqual(catalog_lot.place_of(answer, PLACE.company, PLACE.unit, read), PLACE)
                    continue
                with self.assertRaisesRegex(OpsError, "permissões"):
                    catalog_lot.place_of(answer, PLACE.company, PLACE.unit, read)

    async def test_a_connection_that_ends_during_the_reading_gives_nothing(self):
        places = count()

        def place(*_):
            if next(places):
                raise OpsError("desligada")
            return PLACE

        reading = Mock(only_while=lambda _: nullcontext(), kept_open=lambda: nullasync())
        connections = Mock(**{"of.return_value.reading.return_value": reading})
        with (
            patch.object(catalog_lot, "load_access_settings"),
            patch.object(
                catalog_lot, "load_bling_settings", return_value=BlingSettings(_env_file=None, reads="cadastro")
            ),
            patch.object(catalog_lot, "require_database_settings"),
            patch.object(catalog_lot, "Server"),
            patch.object(catalog_lot, "connect"),
            patch.object(catalog_lot, "Database", return_value=Mock(close=AsyncMock())),
            patch.object(catalog_lot, "service_connections", return_value=connections),
            patch.object(catalog_lot, "place_of", place),
            patch.object(catalog_lot, "take", AsyncMock(return_value=([], {}))),
            self.assertRaisesRegex(OpsError, "desligada"),
        ):
            await catalog_lot.read(PLACE.company, PLACE.unit, ["1"], "teste")


@asynccontextmanager
async def nullasync():
    yield


if __name__ == "__main__":
    unittest.main()
