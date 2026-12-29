"""O que as consultas do assistente respondem: totais e produtos, com o que falta sempre dito. Sem banco e sem rede."""

import types
import unittest
import uuid
from contextlib import nullcontext
from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock

from product_support import SimulatedProducts
from test_assistant_engine import NOW, EngineTestCase, answered

from app.access.links import DepositScope
from app.access.permissions import Permission, Role
from app.assistant import tools
from app.assistant.context import Lookup, Place
from app.assistant.conversations import Kind
from app.assistant.streaming import AnswerFailed, Failure
from app.products.service import Found, ProductsResponse, ProductView, StockState, StockView
from app.products.source import SearchBy
from app.sales_service import RuleRef, SalesTotalResponse, TotalCriteria

PERIOD = {"data_inicial": "2026-12-01", "data_final": "2026-12-07", "periodo": None}


class TotalTests(EngineTestCase):
    def setUp(self):
        super().setUp()
        self.total = SalesTotalResponse(
            data_inicial=date(2026, 12, 1), data_final=date(2026, 12, 7), completo=True, quantidade=2,
            valor=Decimal("1234.50"), ticket_medio=Decimal("617.25"), pedidos_consultados=5, paginas_consultadas=1,
            situacoes_desconhecidas=0, calculado_em=NOW, criterios=TotalCriteria(situacoes=["Atendido"]),
            regra=RuleRef(versao=3, publicada_em=NOW),
        )  # fmt: skip
        self.replace(tools, "total_of", AsyncMock(side_effect=lambda *_, **__: self.total))

    async def ask(self, **changes):
        self.total = self.total.model_copy(update=changes)
        (whole,) = await self.lookup(tools.TOTAL, "Qual o total de 01/12/2026 a 07/12/2026?", **PERIOD)
        return whole

    async def test_the_number_comes_with_the_rule_that_made_it(self):
        whole = await self.ask()
        self.assertEqual((whole.kind, whole.needs), (Kind.LOOKUP, Permission.VIEW_REVENUE))
        self.assertIn("Foram 2", whole.body)
        self.assertIn("R$ 1.234,50", whole.body)
        criteria = dict(whole.detail["criterios"])
        self.assertEqual((criteria["Regra da empresa"], criteria["Pedidos lidos"]), ("versão 3", "5"))
        self.assertNotIn("avisos", whole.detail)
        whole = await self.ask(quantidade=1, regra=RuleRef(versao=0, publicada_em=None))
        self.assertTrue(whole.body.startswith("Foi 1"))
        self.assertEqual(dict(whole.detail["criterios"])["Regra da empresa"], "regra inicial do Teseu")

    async def test_a_partial_number_is_never_said_as_a_total(self):
        whole = await self.ask(
            completo=False,
            motivo_incompleto="O Bling parou de responder.",
            situacoes_desconhecidas=2,
            regra=RuleRef(versao=3, publicada_em=NOW, substituida=True),
        )
        self.assertTrue(whole.body.startswith("Cálculo incompleto: O Bling parou de responder."))
        self.assertEqual(len(whole.detail["avisos"]), 3)


class ProductTests(EngineTestCase):
    def setUp(self):
        super().setUp()
        self.use.run = self.run_use
        self.scope = DepositScope(1, True, {})
        self.result = ProductsResponse(
            pagina=1, tem_mais=False, proxima_pagina=None, produtos=[], avisos=[], escopo="Todos os depósitos",
            fonte="Simulada", simulada=True, estoque_em=NOW, defasado=False,
        )  # fmt: skip
        self.find = self.replace(
            tools, "find_products", AsyncMock(side_effect=lambda *_, **__: Found(self.result, self.scope))
        )

    async def run_use(self, permission, call, **_):
        self.assertEqual(permission, Permission.VIEW_STOCK)
        return await call(types.SimpleNamespace(generation=1, only_while=nullcontext))

    @staticmethod
    def product(available: str | None = "18", state: StockState = StockState.AVAILABLE, code: str | None = "RET-1"):
        stock = StockView(estado=state, disponivel=available and Decimal(available), unidades=[])
        return ProductView(id="1", codigo=code, descricao="Retentor", ativo=True, preco=None, estoque=stock)

    async def ask(self, text="Tem o RET-1?", codigo="RET-1", descricao=None, unidade=None, continua=False, **changes):
        self.result = self.result.model_copy(update=changes)
        asked = {"codigo": codigo, "descricao": descricao, "unidade": unidade, "continua": continua}
        return await self.lookup(tools.PRODUCT, text, SimulatedProducts(), **asked)

    async def test_one_product_is_said_with_what_is_known(self):
        shown, whole = await self.ask(produtos=[self.product()])
        self.assertEqual(shown.data["linhas"], [["RET-1", "Retentor", "18"]])
        self.assertIn("Retentor (código RET-1)", whole.body)
        self.assertIn("18", whole.body)
        self.assertEqual((whole.needs, whole.units, whole.detail["simulada"]), (Permission.VIEW_STOCK, None, True))

    async def test_an_unknown_stock_is_never_zero(self):
        for state in (StockState.UNKNOWN, StockState.PARTIAL, StockState.NO_DEPOSIT, StockState.FAILED):
            shown, whole = await self.ask(produtos=[self.product(None, state, None)])
            self.assertEqual(shown.data["linhas"][0][2], tools._STATES[state])
            self.assertIn("Estoque: ", whole.body)
            self.assertNotIn("0", whole.body)

    async def test_none_or_many_never_become_one(self):
        (whole,) = await self.ask()
        self.assertIn("Não encontrei", whole.body)
        shown, whole = await self.ask(
            "Tem retentor?", None, "retentor", produtos=[self.product()], tem_mais=True, defasado=True, avisos=["Um."]
        )
        self.assertIn("mais de um produto", whole.body)
        self.assertIn("Há mais", shown.data["nota"])
        self.assertEqual(whole.detail["avisos"], ["Um.", "Os saldos têm mais de 15 minutos."])

    async def test_a_seller_answer_keeps_the_units_it_needed(self):
        """As da leitura. O perfil de agora, que aqui já é outro, não entra na conta."""
        read = frozenset({uuid.uuid4(), uuid.uuid4()})
        self.use.role, self.scope = Role.SELLER, DepositScope(1, False, {}, read)
        _, whole = await self.ask(produtos=[self.product()])
        self.assertEqual((whole.units, whole.proof.deposits, whole.proof.generation), (read, self.scope, 1))

    async def test_the_unit_is_one_the_person_reaches(self):
        north, south = Place(uuid.uuid4(), "Norte"), Place(uuid.uuid4(), "Sul")
        self.replace(tools, "places", AsyncMock(return_value=(north, south)))
        _, whole = await self.ask("Tem o RET-1 na Norte?", unidade="Norte", produtos=[self.product()])
        self.assertEqual(
            (self.find.await_args.args[-1], str(north.id) in str(whole.detail["consulta"])), (north.id, True)
        )
        self.find.reset_mock()
        (whole,) = await self.ask("Tem o RET-1 na Leste?", unidade="Leste")
        self.assertEqual(whole.kind, Kind.CLARIFY)
        self.find.assert_not_awaited()

    async def test_a_unit_that_was_lost_is_not_reused(self):
        north, south = Place(uuid.uuid4(), "Norte"), Place(uuid.uuid4(), "Sul")
        before = Lookup(tools.PRODUCT, by=SearchBy.CODE, text="RET-1", unit=north.id, generation=1)
        self.turns = (answered(1, "Tem o RET-1 na Norte?", Kind.LOOKUP, "4", detail={"consulta": before.stored()}),)
        reached = self.replace(tools, "places", AsyncMock(return_value=(north, south)))
        _, whole = await self.ask("E o RET-1?", continua=True, produtos=[self.product()])
        self.assertIn("unidade", dict(whole.detail["criterios"])["Aproveitado da pergunta anterior"])
        self.assertEqual(self.find.await_args.args[-1], north.id)
        self.find.reset_mock()
        reached.return_value = (south,)
        (whole,) = await self.ask("E o RET-1?", continua=True)
        self.assertIn("não está mais entre as suas", whole.body)
        self.find.assert_not_awaited()

    async def test_without_a_source_the_lookup_does_not_exist(self):
        with self.assertRaises(AnswerFailed) as raised:
            await self.lookup(tools.PRODUCT, "Tem o RET-1?", None, codigo="RET-1", descricao=None)
        self.assertEqual(raised.exception.failure, Failure.FORMAT)
        self.find.assert_not_awaited()

    async def test_what_is_missing_is_asked(self):
        for missing, word in (("periodo", "período"), ("produto", "produto"), ("unidade", "unidade")):
            (whole,) = await self.lookup(tools.MISSING, falta=missing)
            self.assertEqual(whole.kind, Kind.CLARIFY)
            self.assertIn(word, whole.body)


if __name__ == "__main__":
    unittest.main()
