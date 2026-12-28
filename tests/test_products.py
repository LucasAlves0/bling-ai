"""Produtos e estoque com uma fonte simulada. Os limites do banco estão em tests/integration/test_deposits.py."""

import unittest
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from app_support import BLING, OWNER, app, session, sign_in
from bling_support import SalesOrdersTestCase
from product_support import SimulatedProducts

from app.access.links import DepositScope
from app.access.permissions import Role
from app.access.team import UnitRef
from app.application import create_app
from app.config import AccessSettings
from app.products.service import NO_SOURCE, available_in
from app.products.source import Balance, Balances
from app.tool_response import ToolCallFailed, UnexpectedToolResponse

CENTRO, NORTE = UnitRef(uuid.uuid4(), "Centro"), UnitRef(uuid.uuid4(), "Norte")


class ProductTestCase(SalesOrdersTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.connect()
        self.source = SimulatedProducts()
        self.scope = AsyncMock(return_value=self.scoped({"10": CENTRO, "20": NORTE}))
        for changed in (
            patch.object(app.state, "product_source", self.source),
            patch("app.routers.products.deposit_scope", self.scope),
        ):
            changed.start()
            self.addCleanup(changed.stop)

    @staticmethod
    def scoped(units: dict[str, UnitRef], *, whole: bool = True, generation: int = 1) -> DepositScope:
        return DepositScope(generation, whole, units)

    async def search(self, busca: str = "borracha", status: int = 200, **params) -> dict:
        answer = await self.http.get("/produtos", params={"busca": busca, **params})
        self.assertEqual(answer.status_code, status, answer.text)
        return answer.json()

    async def stock(self, product: str = "1", **params) -> dict:
        body = await self.search(product, por="id", **params)
        return body["produtos"][0]["estoque"]


class CatalogTests(ProductTestCase):
    async def test_a_code_is_text_and_never_replaced_by_a_similar_one(self):
        for code, product in (("0012", "1"), ("12", "2"), ("0012-A", "3")):
            found = await self.search(code, por="codigo")
            self.assertEqual([(one["id"], one["codigo"]) for one in found["produtos"]], [(product, code)])
        self.assertIn("parecidos", (await self.search("0012", por="codigo"))["avisos"][0])
        nothing = await self.search("001", por="codigo")
        self.assertEqual((nothing["produtos"], len(nothing["avisos"])), ([], 1))

    async def test_two_products_with_the_same_code_are_both_shown(self):
        self.source.products[1] = self.source.products[0].__class__("2", "0012", "Outro produto fictício")
        found = await self.search("0012", por="codigo")
        self.assertEqual([one["id"] for one in found["produtos"]], ["1", "2"])

    async def test_a_price_is_shown_only_with_its_origin(self):
        first, second = (await self.search())["produtos"][:2]
        self.assertEqual(first["preco"], {"valor": "19.9", "moeda": "BRL", "origem": "Preço de venda do cadastro"})
        self.assertIsNone(second["preco"])

    async def test_pages_and_limits(self):
        page = await self.search(limite=1, pagina=2)
        self.assertEqual((page["pagina"], page["proxima_pagina"], page["produtos"][0]["id"]), (2, 3, "2"))
        for wrong in ({"busca": "ab"}, {"busca": " "}, {"busca": "x" * 101}, {"limite": 51}, {"pagina": 0}):
            await self.search(**{"status": 422, **wrong})
        self.assertEqual(self.source.asked, [("10", "20")])

    async def test_without_a_proven_source_nothing_is_invented(self):
        with patch.object(app.state, "product_source", None):
            self.assertEqual((await self.search(status=503))["detail"], NO_SOURCE)
            status = (await self.http.get("/produtos/situacao")).json()
        self.assertEqual((status["disponivel"], status["motivo"], status["unidades"]), (False, NO_SOURCE, []))
        status = (await self.http.get("/produtos/situacao")).json()
        self.assertEqual((status["disponivel"], status["simulada"], len(status["unidades"])), (True, True, 2))

    def test_a_simulated_source_never_starts_in_production(self):
        settings = AccessSettings(_env_file=None).model_copy(update={"environment": "production"})
        with patch.object(type(BLING), "check"), self.assertRaisesRegex(RuntimeError, "simulada"):
            create_app(settings, BLING, SimulatedProducts())


class StockTests(ProductTestCase):
    async def test_zero_negative_unknown_and_partial_are_different_things(self):
        for amounts, state, total in (
            (("3", "2"), "disponivel", "5"),
            (("0", "0"), "zero", "0"),
            (("1", "-4"), "negativo", "-3"),
            (("3", None), "parcial", None),
            ((None, None), "desconhecido", None),
            (("2.5", "0.5"), "disponivel", "3"),
        ):
            for deposit, amount in zip(("10", "20"), amounts, strict=True):
                self.source.put("1", deposit, amount, physical="9")
            with self.subTest(amounts=amounts):
                stock = await self.stock()
                self.assertEqual((stock["estado"], stock["disponivel"]), (state, total))
        self.source.stock.clear()  # o depósito que falta na resposta não vale zero
        self.assertEqual((await self.stock())["estado"], "desconhecido")

    async def test_what_is_available_never_comes_from_what_is_physical(self):
        self.source.put("1", "10", None, physical="9")
        (deposit,) = [
            one for unit in (await self.stock())["unidades"] for one in unit["depositos"] if one["codigo"] == "10"
        ]
        self.assertEqual(
            [deposit[name] for name in ("nome", "estado", "disponivel", "fisico", "reservado")],
            ["Prateleira", "desconhecido", None, "9", None],
        )

    async def test_a_deposit_counts_once(self):
        self.source.put("1", "10", "3")
        self.source.put("1", "20", "2")
        self.source.extra = [Balance("1", "10", Decimal(3))]  # a mesma linha outra vez
        self.assertEqual((await self.stock())["disponivel"], "5")
        self.source.extra = [Balance("1", "10", Decimal(8))]  # duas verdades: nenhuma vale
        self.assertEqual((await self.stock())["estado"], "parcial")

    async def test_who_reaches_one_unit_never_asks_for_the_others(self):
        self.source.put("1", "10", "3")
        self.source.put("1", "20", "50")
        for role in (Role.MANAGER, Role.SELLER):
            sign_in(self, session(role=role))
            self.scope.return_value = self.scoped({"10": CENTRO}, whole=False)
            self.source.asked.clear()
            stock = await self.stock()
            self.assertEqual(
                (stock["disponivel"], [one["unidade"]["nome"] for one in stock["unidades"]]), ("3", ["Centro"])
            )
            self.assertEqual(self.source.asked, [("10",)])
        self.scope.return_value = self.scoped({}, whole=False)
        self.assertEqual((await self.stock())["estado"], "sem_deposito")
        self.assertEqual(len(self.source.asked), 1)  # sem depósito, o saldo nem é pedido

    async def test_the_whole_company_also_sees_what_nobody_linked(self):
        self.source.put("1", "10", "3")
        self.source.put("1", "20", "2")
        self.scope.return_value = self.scoped({"10": CENTRO})
        units = (await self.stock())["unidades"]
        self.assertEqual(
            [(one["unidade"] and one["unidade"]["nome"], one["disponivel"]) for one in units],
            [("Centro", "3"), (None, "2")],
        )
        body = await self.search("1", por="id", unidade=str(CENTRO.id))
        self.assertEqual((body["escopo"], body["produtos"][0]["estoque"]["disponivel"]), ("Centro", "3"))

    async def test_the_products_survive_a_failure_of_the_stock(self):
        self.source.fail = ToolCallFailed("texto do Bling que ninguém deve ver")
        with self.assertLogs("uvicorn.error", "ERROR") as logs:
            body = await self.search()
        self.assertEqual({one["estoque"]["estado"] for one in body["produtos"]}, {"indisponivel"})
        self.assertIn("sem saldo", body["avisos"][0])
        self.assertNotIn("ninguém deve ver", str(body) + str(logs.output))
        self.source.fail, self.source.extra = None, [Balance("1", "99", Decimal(1))]  # não foi pedido
        with self.assertLogs("uvicorn.error", "ERROR"):
            self.assertEqual((await self.stock())["estado"], "indisponivel")

    async def test_an_old_balance_says_so(self):
        self.source.put("1", "10", "3")
        self.source.read_at = datetime.now(UTC) - timedelta(minutes=16)
        self.assertTrue((await self.search())["defasado"])
        self.source.read_at = None
        self.assertFalse((await self.search())["defasado"])


class ChangeTests(ProductTestCase):
    """O que muda enquanto o Bling responde. D6-06 e D6-08 valem aqui também."""

    async def test_a_link_removed_midway_discards_everything(self):
        self.scope.side_effect = [self.scoped({"10": CENTRO}), self.scoped({})]
        self.assertIn("mudaram", (await self.search(status=503))["detail"])

    async def test_no_stock_is_asked_with_the_units_of_before(self):
        """D7-02: a permissão de ver estoque continua, por outra unidade. Só o alcance mudou."""
        before = self.scoped({"10": CENTRO, "20": NORTE}, whole=False)
        after = self.scoped({"20": NORTE}, whole=False)

        async def lose_a_unit(what: str) -> None:
            if what == "balances":  # o alcance foi lido, e a consulta de saldo está saindo
                self.scope.return_value = after

        self.scope.return_value = before
        self.source.before = lose_a_unit
        with self.assertNoLogs("uvicorn.error", "ERROR"):
            self.assertIn("mudaram", (await self.search(status=503))["detail"])
        self.assertEqual(self.source.answered, ["search"])

    async def test_neither_is_the_list_of_deposits(self):
        async def stop_seeing_everything(what: str) -> None:
            if what == "search":
                self.scope.return_value = self.scoped({"20": NORTE}, whole=False)

        self.source.before = stop_seeing_everything
        await self.search(status=503)
        self.assertEqual(self.source.answered, ["search"])

    async def test_a_link_of_another_connection_is_not_used(self):
        self.scope.return_value = self.scoped({"10": CENTRO}, generation=2)
        with self.assertLogs("uvicorn.error", "ERROR"):
            await self.search(status=502)
        self.assertEqual(self.source.asked, [])

    async def test_the_end_of_the_connection_midway_discards_everything(self):
        async def disconnect(what: str) -> None:
            if what == "balances":
                await self.connections.store.withdraw(OWNER)

        self.source.before = disconnect
        self.assertIn("Reconecte", (await self.search(status=409))["detail"])


class AvailabilityTests(unittest.TestCase):
    """O que a avaliação de uma sugestão usa."""

    def test_the_sum_only_exists_with_every_deposit(self):
        rows = [
            Balance("1", "10", Decimal(2)),
            Balance("1", "20", Decimal("0.5")),
            Balance("2", "10", Decimal(9)),
            Balance("3", "10", Decimal(9)),
            Balance("3", "20", None, Decimal(4)),  # o físico não entra no lugar do disponível
        ]
        balances = Balances(tuple(rows), datetime.now(UTC))
        found = available_in(balances, ["1", "2", "3", "4"], ["10", "20"])
        self.assertEqual(found, {"1": Decimal("2.5"), "2": None, "3": None, "4": None})
        self.assertEqual(available_in(Balances((), datetime.now(UTC)), ["1"], []), {"1": None})
        disagree = Balances((rows[0], Balance("1", "10", Decimal(7))), datetime.now(UTC))
        self.assertEqual(available_in(disagree, ["1"], ["10"]), {"1": None})
        with self.assertRaises(UnexpectedToolResponse):
            available_in(balances, ["1"], ["10", "20"])  # veio o que ninguém pediu


if __name__ == "__main__":
    unittest.main()
