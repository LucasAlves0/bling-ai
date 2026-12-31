"""O lote do catálogo: só os produtos pedidos, só os campos da base, e nada sem a autorização. Produtos inventados."""

import json
import logging
import tempfile
import unittest
import uuid
from contextlib import asynccontextmanager, contextmanager, redirect_stderr, redirect_stdout
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from io import StringIO
from itertools import count
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import psycopg
from test_erp_reading import Mcp

from app.access.permissions import AccessDenied
from app.bling_mcp import READ_TOOLS
from app.config import AccessConfigurationError, BlingSettings
from app.database.errors import DatabaseUnavailable
from app.log_safety import install_sdk_log_redaction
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
        many = [*many, last]
        pages = [many[0], *(page for now in range(1, 20) for page in (many[now], many[now - 1]))]
        # 3 consultas de produtos, 20 páginas de categorias com 19 relidas, e 30 detalhes.
        some = listed(*codes)
        del some["_meta"]  # sem o aviso, a lista de produtos custa mais duas
        bling = Mcp(some, {"data": []}, some, *pages, *details)
        lot, _ = await catalog_lot.take(bling, codes)
        self.assertEqual(
            (len(lot), len(bling.asked)), (30, 72)
        )  # 3 de produtos, 20 páginas de categorias com 19 relidas e 30 detalhes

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
        self.assertEqual({one.name for one in self.folder.iterdir()}, {"codigos.txt", "catalogo.json"})  # nem a trilha

    def test_when_only_the_lot_fails_the_trail_does_not_stay(self):
        link, calls = catalog_lot.os.link, count()

        def second_fails(*places):
            if next(calls):
                raise OSError
            link(*places)

        with patch.object(catalog_lot.os, "link", second_fails):
            self.assertIn("Não foi possível gravar", self.run_it([([], {}, PLACE)]))
        self.assertEqual([one.name for one in self.folder.iterdir()], ["codigos.txt"])

    def test_a_mistake_of_use_is_a_sentence_and_not_a_traceback(self):
        self.codes.write_bytes("0012-A\n".encode("utf-16"))
        self.assertIn("UTF-8", self.run_it([]))
        self.codes.unlink()
        self.assertIn("Não foi possível ler os códigos", self.run_it([]))
        self.codes.write_text("1", "utf-8")
        for wrong, said in (
            (AccessConfigurationError("ACCESS_X"), "ACCESS_X"), (DatabaseUnavailable(), "indisponível"),
            (AccessDenied(), "permissão"), (psycopg.OperationalError("senha=segredo"), "PostgreSQL"),
        ):  # fmt: skip
            with self.subTest(said):
                shown = self.run_it(wrong)
                self.assertIn(said, shown)
                self.assertNotIn("segredo", shown)

    def test_the_sdk_never_logs_an_answer(self):
        self.addCleanup(install_sdk_log_redaction)
        shown = StringIO()

        async def logs(*_):
            with redirect_stderr(shown):
                install = logging.getLogger("mcp").handlers
                self.assertTrue(install)  # posto por este comando, antes de abrir a conexão
                install[-1].setStream(shown)
                try:
                    raise ValueError("CUSTO-FICTICIO-55")
                except ValueError:
                    logging.getLogger("mcp.client.streamable_http").exception("CUSTO-FICTICIO-55")
            return [], {}, PLACE

        for one in [*logging.getLogger("mcp").handlers]:
            logging.getLogger("mcp").removeHandler(one)
        self.run_it(logs)
        self.assertIn("ValueError", shown.getvalue())
        self.assertNotIn("CUSTO-FICTICIO-55", shown.getvalue())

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

    async def refusal(self, places, take) -> str:
        """Um leitor que confere antes de cada consulta, como o de verdade, e devolve a recusa intacta."""
        checks: list = []

        @contextmanager
        def only_while(check):
            checks.append(check)
            yield

        self.asked = 0

        async def ask():
            for check in checks:
                await check()
            self.asked += 1

        def place(*_):
            found = places.pop(0) if len(places) > 1 else places[0]
            if isinstance(found, Exception):
                raise found
            return found

        reading = Mock(only_while=only_while, kept_open=lambda: nullasync(), ask=ask)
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
            patch.object(catalog_lot, "take", take),
            self.assertRaises(OpsError) as raised,
        ):
            await catalog_lot.read(PLACE.company, PLACE.unit, ["1"], "teste")
        return str(raised.exception)

    async def test_the_place_is_checked_before_each_call_and_at_the_end(self):
        async def twice(reading, _):
            await reading.ask()
            await reading.ask()
            return [], {}

        other = replace(PLACE, generation=4)
        for places, asked, why in (
            ([PLACE, PLACE, other], 1, "A conexão mudou"),  # entre a primeira consulta e a segunda
            ([PLACE, OpsError("desligada")], 0, "desligada"),
            ([PLACE, PLACE, PLACE, other], 2, "A conexão mudou"),  # durante a última
        ):
            with self.subTest(why, asked=asked):
                self.assertIn(why, await self.refusal(places, twice))
                self.assertEqual(self.asked, asked)

    async def test_the_reason_of_a_refusal_is_not_traded_for_try_again(self):
        why = "O Bling não devolveu só os produtos pedidos. Nada foi gravado."
        self.assertEqual(await self.refusal([PLACE], AsyncMock(side_effect=OpsError(why))), why)


@asynccontextmanager
async def nullasync():
    yield


if __name__ == "__main__":
    unittest.main()
