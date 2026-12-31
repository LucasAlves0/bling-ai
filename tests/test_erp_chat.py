"""As perguntas sobre os outros módulos do Bling, do texto da pessoa à resposta, com o Bling simulado e sem banco."""

import json
import unittest
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx2
from mcp_types import CallToolResult
from product_support import SimulatedProducts, SimulatedSold

from app.access.context import Identity
from app.access.links import DepositScope, UnitRef
from app.access.permissions import Access, Permission, Role
from app.assistant import erp, erp_answers, tools
from app.assistant.context import Before, Lookup, Place
from app.assistant.context import read as recall
from app.assistant.contracts import Message, Speaker, ToolProposed
from app.assistant.conversations import Kind
from app.assistant.erp import ERP, Topic
from app.assistant.simulated import propose
from app.bling_mcp import READ_TOOLS
from app.business_rules.versions import RulesVersion
from app.erp import reader as erp_reader
from app.erp.coverage import TOOLS, Data, operations, tools_of
from app.erp.rest import BlingRest
from app.sales_service import QueryFailed

NOW = datetime(2026, 12, 24, 15, tzinfo=UTC)
WHO = Identity(uuid.uuid4(), uuid.uuid4())
PERSON = "Cliente Fictício da Silva"
SECRET = "111.222.333-44"  # noqa: S105 (um documento inventado)
MONTH = "de 01/12/2026 a 23/12/2026"


class Bling:
    """Responde por operação, e confere que só chega o que o contrato aceita."""

    generation = 7

    def __init__(self) -> None:
        self.answers: dict[str, Any] = {}  # por operação: uma lista de registros, ou uma função dos argumentos
        self.asked: list[tuple[str, dict[str, Any]]] = []
        self.enabled = frozenset(Data)
        self.gateway: BlingRest | None = None
        self.before = AsyncMock()

    @property
    def tools(self) -> frozenset[str]:
        return READ_TOOLS | tools_of(self.enabled)

    @property
    def has_rest(self) -> bool:
        return self.gateway is not None

    async def verify(self) -> None:
        await self.before()

    def rows(self, path: str, arguments: dict[str, Any]) -> Any:
        self.asked.append((path, arguments))
        found = self.answers.get(path, [])
        return found(arguments) if callable(found) else found

    async def call_read_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        if name not in self.tools:
            raise ValueError("Ferramenta não permitida.")
        await self.before()
        path = TOOLS[name]
        if not arguments.keys() <= operations()[path].parameters.keys():
            raise AssertionError(arguments)
        found = self.rows(path, arguments)
        body = found if isinstance(found, dict) and "data" in found else {"data": found, "_meta": {"has_more": False}}
        return CallToolResult(content=[], structured_content=json.loads(json.dumps(body)))

    async def call_rest(self, path: str, arguments: dict[str, Any]) -> Any:
        await self.before()
        self.asked.append((path, arguments))
        return await self.gateway.get(WHO, path, arguments)


class Use:
    database = None

    def __init__(self, bling: Bling, role: Role = Role.OWNER, extras: Sequence[Permission] = ()) -> None:
        self.bling, self.role, self.extras = bling, role, frozenset(extras)
        self.required: list[Permission] = []

    async def rules(self) -> RulesVersion:
        return RulesVersion(None)

    async def access(self) -> Access:
        return Access(WHO.user_id, WHO.company_id, self.role, frozenset(), self.extras)

    async def require(self, permission: Permission) -> None:
        self.required.append(permission)

    async def run(self, permission, call, *, unit=None):
        self.required.append(permission)
        return await call(_Guarded(self.bling))


class _Guarded:
    """`only_while` de verdade confere antes de cada leitura. Aqui, também."""

    def __init__(self, bling: Bling) -> None:
        self._bling, self._checks = bling, []

    def __getattr__(self, name):
        return getattr(self._bling, name)

    def only_while(self, check):
        guarded = self

        class _While:
            def __enter__(self):
                guarded._checks.append(check)

            def __exit__(self, *_):
                guarded._checks.pop()

        return _While()

    async def _checked(self, call):
        for check in self._checks:
            await check()
        return await call()

    async def call_read_tool(self, name, arguments):
        return await self._checked(lambda: self._bling.call_read_tool(name, arguments))

    async def call_rest(self, path, arguments):
        return await self._checked(lambda: self._bling.call_rest(path, arguments))

    async def verify(self):
        await self._checked(self._bling.verify)


def owed(number: int, day: str, value: Any, state: int = 1) -> dict[str, Any]:
    return {
        "id": number, "situacao": state, "vencimento": day, "valor": value, "dataEmissao": "2026-12-01",
        "contato": {"id": 5, "nome": PERSON, "numeroDocumento": SECRET}, "linkBoleto": "https://exemplo.test/x",
    }  # fmt: skip


def note(number: int, state: int, day: str = "2026-12-02 10:00:00") -> dict[str, Any]:
    return {
        "id": number, "numero": str(number), "situacao": state, "dataEmissao": day, "chaveAcesso": "9" * 44,
        "contato": {"id": 5, "nome": PERSON, "numeroDocumento": SECRET, "endereco": {"cep": "00000-000"}},
    }  # fmt: skip


def bought(number: int, supplier: int, total: Any, state: int = 1, expected: str = "2026-12-10") -> dict[str, Any]:
    return {
        "id": number, "numero": number, "data": "2026-12-03", "dataPrevista": expected, "total": total,
        "fornecedor": {"id": supplier}, "situacao": {"id": state, "valor": 0},
    }  # fmt: skip


MODULES = [{"id": 98, "nome": "Vendas", "descricao": "Pedidos de Venda"},
           {"id": 99, "nome": "Compras", "descricao": "Pedidos de Compra"}]  # fmt: skip
STEPS = [
    {"id": 1, "situacaoOrigem": {"id": 1, "nome": "Em aberto"}, "situacaoDestino": {"id": 2, "nome": "Atendido"}},
    {"id": 2, "situacaoOrigem": {"id": 1, "nome": "Em aberto"}, "situacaoDestino": {"id": 3, "nome": "Cancelado"}},
    {"id": 3, "situacaoOrigem": {"id": 1, "nome": "Em aberto"}, "situacaoDestino": {"id": 4, "nome": "Na alfândega"}},
]
TRANSITIONS = "/situacoes/modulos/{idModuloSistema}/transicoes"


class ErpChatCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.bling = Bling()
        self.use = Use(self.bling)
        self.before = Before()
        self.products: SimulatedProducts | None = SimulatedProducts()
        self.sold: SimulatedSold | None = SimulatedSold()
        self.places = self.replace(tools, "places", AsyncMock(return_value=(Place(uuid.uuid4(), "Centro"),)))
        self.scope = DepositScope(7, True, {"10": UnitRef(uuid.uuid4(), "Centro")})
        self.replace(tools, "deposit_scope", AsyncMock(side_effect=lambda *_, **__: self.scope))
        self.on = True

    def replace(self, target, name, value):
        changed = patch.object(target, name, value)
        changed.start()
        self.addCleanup(changed.stop)
        return value

    async def ask(self, message: str, **proposed: Any) -> tools.Outcome:
        access = await self.use.access()
        allowed = tools.offered(access, self.products, self.sold, False, self.on)
        offered = tools.narrowed(allowed, message, self.before)
        self.names = [one.name for one in offered]
        history = []
        if self.before.lookup:
            made = f"[A aplicação respondeu com a consulta {self.before.lookup.summary()}. O resultado não está aqui.]"
            history = [Message(Speaker.PERSON, "antes"), Message(Speaker.ASSISTANT, made)]
        found = propose(message, self.names, history)
        self.assertIsInstance(found, ToolProposed, found)
        self.proposed = found.name
        asked = tools.Asked(
            self.use, WHO, message, self.products, NOW, self.before, sold=self.sold, erp=self.on
        )  # fmt: skip
        outcome = await tools.run(found.name, found.arguments | proposed, asked)
        if kept := (outcome.whole.detail or {}).get("consulta"):
            self.before = Before(recall(json.loads(json.dumps(kept))))
        return outcome

    def sent(self, path: str) -> list[dict[str, Any]]:
        return [
            {key: value for key, value in arguments.items() if key not in ("pagina", "limite")}
            for asked, arguments in self.bling.asked
            if asked == path
        ]


class FinanceTests(ErpChatCase):
    async def test_what_is_due_in_a_period_is_summed_exactly(self) -> None:
        self.bling.answers["/contas/receber"] = [owed(1, "2026-12-10", 0.1), owed(2, "2026-12-05", 0.2, 3)]
        done = await self.ask(f"Quais contas a receber em aberto vencem {MONTH}?")
        self.assertIs(done.whole.kind, Kind.LOOKUP)
        self.assertIn("2 contas a receber, em aberto, inteiras ou em parte, somando R$ 0,30.", done.whole.body)
        self.assertEqual(
            self.sent("/contas/receber"),
            [{"tipoFiltroData": "V", "dataInicial": "2026-12-01", "dataFinal": "2026-12-23", "situacoes": [1, 3]}],
        )
        self.assertEqual(done.table["linhas"][0], ["05/12/2026", PERSON, "Recebida em parte", "R$ 0,20"])
        self.assertTrue(any("não diz quanto falta" in one for one in done.whole.detail["avisos"]))
        self.assertEqual(done.whole.needs, (Permission.VIEW_FINANCE, Permission.VIEW_CUSTOMERS))
        self.assertIsNone(done.whole.units)
        self.assertNotIn(PERSON, done.whole.body + json.dumps(done.whole.detail))
        self.assertNotIn(SECRET, repr(done))
        self.assertNotIn("exemplo.test", repr(done))

    async def test_what_was_received_uses_the_date_it_was_received(self) -> None:
        self.bling.answers["/contas/receber"] = [owed(1, "2026-11-10", 50, 2)]
        done = await self.ask("Quanto recebemos em dezembro de 2026?")
        self.assertIn("1 conta recebida, somando R$ 50,00", done.whole.body)
        (sent,) = self.sent("/contas/receber")
        self.assertEqual((sent["tipoFiltroData"], sent["situacoes"]), ("R", [2, 3]))

    async def test_what_came_in_only_in_part_is_said_apart(self) -> None:
        self.bling.answers["/contas/receber"] = [owed(1, "2026-12-10", 50, 2), owed(2, "2026-12-11", 80, 3)]
        done = await self.ask("Quanto recebemos em dezembro de 2026?")
        self.assertIn(
            "1 conta recebida, somando R$ 50,00. Outras recebidas em parte: 1 conta de R$ 80,00", done.whole.body
        )

    async def test_without_a_state_what_is_paid_is_not_added_to_what_is_due(self) -> None:
        self.bling.answers["/contas/pagar"] = [
            owed(number, "2026-12-10", 100, state) | {"contato": {"id": 5}}
            for number, state in ((1, 1), (2, 2), (3, 5))
        ]
        done = await self.ask(f"Contas a pagar {MONTH}")
        self.assertTrue(done.whole.body.startswith("3 contas a pagar. "), done.whole.body)
        self.assertIn("Paga: 1, R$ 100,00", done.whole.body)
        self.assertNotIn("300", done.whole.body)

    async def test_the_date_that_was_said_is_the_one_that_filters(self) -> None:
        for message in (
            "Contas a pagar vencidas emitidas em novembro de 2026", f"Contas a pagar lançadas com vencimento {MONTH}",
        ):  # fmt: skip
            with self.subTest(message):
                self.before = Before()
                self.assertIs((await self.ask(message)).whole.kind, Kind.CLARIFY)
        self.assertEqual(self.bling.asked, [])
        self.before = Before()
        done = await self.ask(f"Contas pagas com vencimento {MONTH}")
        self.assertIn("dataVencimentoInicial", self.sent("/contas/pagar")[0])
        self.assertFalse(any("quitação" in one for one in done.whole.detail.get("avisos", [])))

    async def test_what_will_be_due_leaves_out_what_is_late(self) -> None:
        self.bling.answers["/contas/receber"] = [owed(1, "2026-12-28", 10)]
        for state in ("a vencer", "em aberto a vencer"):
            with self.subTest(state):
                self.before = Before()
                done = await self.ask(f"Contas a receber {state} em dezembro de 2026")
                self.assertIn("1 conta a receber, a vencer, inteiras ou em parte, somando R$ 10,00", done.whole.body)
                sent = self.sent("/contas/receber")[-1]
                self.assertEqual((sent["dataInicial"], sent["dataFinal"]), ("2026-12-24", "2026-12-31"))
        self.before = Before()
        done = await self.ask("Contas a receber a vencer em novembro de 2026")
        self.assertEqual((done.whole.kind, "já passou" in done.whole.body), (Kind.REFUSED, True))
        self.before = Before()
        self.assertIs((await self.ask("Contas a pagar a vencer emitidas em novembro de 2026")).whole.kind, Kind.CLARIFY)

    async def test_issued_and_paid_are_two_dates(self) -> None:
        for message in (
            "Contas a pagar emitidas e pagas em novembro de 2026", "Contas pagas e emitidas em novembro de 2026",
            "Contas a receber emitidas e recebidas em novembro de 2026",
            "Contas a pagar que foram emitidas e foram pagas em novembro de 2026",
            "Contas a pagar emitidas e também pagas em novembro de 2026",
        ):  # fmt: skip
            with self.subTest(message):
                self.before = Before()
                done = await self.ask(message)
                self.assertEqual((done.whole.kind, "quitação?" in done.whole.body), (Kind.CLARIFY, True))
        self.before = Before()
        done = await self.ask("Contas a pagar com vencimento em novembro e data de pagamento em dezembro de 2026")
        self.assertEqual(done.whole.body, "Devo usar a data de vencimento ou a de quitação?")
        self.assertEqual(self.bling.asked, [])

    async def test_only_what_was_paid_has_a_date_of_payment(self) -> None:
        for message in (
            "Contas a pagar pendentes de pagamento em dezembro de 2026",
            "Contas a pagar para pagamento em dezembro de 2026",
            "Contas a pagar vencidas com data de pagamento em novembro de 2026",
        ):  # fmt: skip
            with self.subTest(message):
                self.before = Before()
                self.assertIs((await self.ask(message)).whole.kind, Kind.CLARIFY)
        self.assertEqual(self.bling.asked, [])
        self.before = Before()
        await self.ask("Contas pagas com data de pagamento em novembro de 2026")
        self.assertIn("dataPagamentoInicial", self.sent("/contas/pagar")[0])
        many = len(self.bling.asked)
        self.assertIs((await self.ask("E as contas a pagar em aberto?", continua=True)).whole.kind, Kind.CLARIFY)
        self.assertEqual(len(self.bling.asked), many)

    async def test_a_name_that_is_not_understood_is_never_dropped_in_silence(self) -> None:
        for message in (
            "Contas a receber de dezembro de 2026 com nome Silva por favor",
            "Quais categorias com nome Borracha temos?",
            "Quais clientes chamados Silva ativos?", "Procure o cliente chamado Maria de ontem",
        ):  # fmt: skip
            with self.subTest(message):
                self.before = Before()
                self.assertIs((await self.ask(message)).whole.kind, Kind.CLARIFY)
        self.assertEqual(self.bling.asked, [])

    async def test_the_issue_date_of_a_bill_to_pay_cannot_be_checked_and_that_is_told(self) -> None:
        bill = {"id": 1, "situacao": 1, "vencimento": "2026-12-10", "valor": 5}  # como no contrato: sem a emissão
        self.bling.answers["/contas/pagar"] = [bill]
        done = await self.ask("Contas a pagar emitidas em novembro de 2026")
        self.assertTrue(any("não pude conferir o período" in one for one in done.whole.detail["avisos"]))
        self.before = Before()
        done = await self.ask(f"Contas a pagar {MONTH}")
        self.assertFalse(any("não pude conferir" in one for one in done.whole.detail.get("avisos", [])))

    async def test_the_period_of_before_keeps_the_date_it_was_about(self) -> None:
        await self.ask("Contas a receber emitidas em novembro de 2026")
        await self.ask("E as contas a receber canceladas?", continua=True)
        self.assertEqual([one["tipoFiltroData"] for one in self.sent("/contas/receber")], ["E", "E"])
        await self.ask("E as contas a receber de dezembro de 2026?", continua=True)
        self.assertEqual(self.sent("/contas/receber")[-1]["tipoFiltroData"], "V")

    async def test_an_answer_without_data_is_a_failure_and_not_zero_bills(self) -> None:
        with patch.object(Bling, "call_read_tool", AsyncMock(return_value=CallToolResult(
            content=[], structured_content={"message": "erro interno"}
        ))), self.assertRaises(QueryFailed):  # fmt: skip
            await self.ask("Contas a pagar vencidas")

    async def test_the_sales_never_answer_for_another_subject(self) -> None:
        """O modelo propõe vendas, e a aplicação leu compras ou contas. Vale com a leitura do Bling desligada."""
        dates = {"data_inicial": "2026-11-01", "data_final": "2026-11-30", "periodo": None, "unidade": None}
        for on in (True, False):
            for message, name, more in (
                ("Pedidos de compra cancelados em novembro de 2026", tools.ORDERS,
                 {"grupo": "canceladas", "pagina": 1, "limite": 100}),
                ("Qual o total das contas a receber do cliente Souza em novembro de 2026?", tools.TOTAL, {}),
            ):  # fmt: skip
                with self.subTest(message, on=on):
                    asked = tools.Asked(self.use, WHO, message, self.products, NOW, Before(), erp=on)
                    done = await tools.run(name, dates | {"continua": False} | more, asked)
                    self.assertIs(done.whole.kind, Kind.CLARIFY, done.whole.body)
                    allowed = tools.offered(await self.use.access(), self.products, self.sold, False, on)
                    if on:
                        self.assertNotIn(name, [one.name for one in tools.narrowed(allowed, message, Before())])
        self.assertEqual((self.bling.asked, self.use.required), ([], []))

    async def test_the_orders_that_came_in_are_sales_and_not_money(self) -> None:
        for message, topic in (
            ("Quantos pedidos recebemos em 28/12/2026?", None), ("Quantos pedidos nós já recebemos hoje?", None),
            ("Recebemos quantos pedidos ontem?", None), ("Pedidos que recebemos ontem", None),
            ("Quantas vendas recebemos hoje?", None), ("Recebemos muitos pedidos ontem?", None),
            ("Quanto recebemos em dezembro de 2026?", Topic.RECEIVABLE),
            ("Quanto recebemos dos pedidos de novembro de 2026?", Topic.RECEIVABLE),
            ("Quanto recebemos pelas vendas de novembro de 2026?", Topic.RECEIVABLE),
            ("Dos pedidos de ontem, quanto recebemos?", Topic.RECEIVABLE),
            ("Quanto recebemos este mês das vendas?", Topic.RECEIVABLE),
            ("Quanto nós recebemos este mês das vendas?", Topic.RECEIVABLE),
            ("Quanto recebemos em dezembro pelos pedidos?", Topic.RECEIVABLE),
            ("Quanto recebemos em vendas hoje?", Topic.RECEIVABLE),
            ("Quanto já recebemos das nossas vendas este mês?", Topic.RECEIVABLE),
            ("Quanto já recebemos de todas as vendas?", Topic.RECEIVABLE),
            ("Recebemos quanto das nossas vendas?", Topic.RECEIVABLE),
            ("Quanto recebemos com vendas ontem?", Topic.RECEIVABLE),
            ("Recebemos mais de 10 pedidos hoje?", None),
            ("Recebemos o pedido de compra de ontem?", Topic.RECEIVABLE),
            ("Contas a receber dos pedidos que recebemos", Topic.RECEIVABLE),
        ):  # fmt: skip
            with self.subTest(message):
                self.assertEqual(erp.read(message).topic, topic)
                self.assertEqual(tools._not_of_sales(message, Before()), topic is not None)
        for nameless in ("     ?", "´´´"):
            self.assertIsNone(erp.read(f"Total de vendas do cliente chamado {nameless}").text)

    async def test_all_of_them_forgets_the_state_of_before(self) -> None:
        for second in ("e todas?", f"Contas a pagar {MONTH}"):
            with self.subTest(second):
                self.before = Before()
                self.bling.asked.clear()
                await self.ask(f"Contas a pagar canceladas {MONTH}")
                await self.ask(second, continua=True)
                self.assertEqual([one.get("situacao") for one in self.sent("/contas/pagar")], [5, None])

    async def test_the_cancelled_of_the_bills_are_not_the_cancelled_sales(self) -> None:
        await self.ask(f"Contas a pagar {MONTH}")
        allowed = tools.offered(await self.use.access(), self.products, self.sold, False, True)
        names = [one.name for one in tools.narrowed(allowed, "e as canceladas?", self.before)]
        self.assertIn(ERP, names)
        self.assertNotIn(tools.ORDERS, names)
        self.assertIn(
            tools.ORDERS, [one.name for one in tools.narrowed(allowed, "e os pedidos cancelados?", self.before)]
        )
        proposed = {
            "data_inicial": None, "data_final": None, "periodo": None, "unidade": None, "continua": True,
            "grupo": "canceladas", "pagina": 1, "limite": 100,
        }  # fmt: skip
        asked = tools.Asked(self.use, WHO, "e as canceladas?", self.products, NOW, self.before, erp=True)
        self.assertIs((await tools.run(tools.ORDERS, proposed, asked)).whole.kind, Kind.CLARIFY)

    async def test_overdue_bills_need_no_period(self) -> None:
        self.bling.answers["/contas/pagar"] = lambda sent: [
            owed(sent["situacao"], "2026-12-20", 10, sent["situacao"]) | {"contato": {"id": 5}}
        ]
        done = await self.ask("Contas a pagar vencidas")
        self.assertIn("2 contas a pagar, vencidas e ainda em aberto, somando R$ 20,00", done.whole.body)
        first, second = self.sent("/contas/pagar")
        self.assertEqual((first["situacao"], second["situacao"]), (1, 3))
        self.assertEqual(first["dataVencimentoFinal"], "2026-12-23")  # ontem
        self.assertEqual(first["dataVencimentoInicial"], "2025-12-24")
        self.assertTrue(any("desde 24/12/2025" in one for one in done.whole.detail["avisos"]))
        asked = await self.ask("e as abertas?")  # ninguém disse aquele período: ele não vale para as que vão vencer
        self.assertIs(asked.whole.kind, Kind.CLARIFY)
        self.assertEqual(len(self.sent("/contas/pagar")), 2)

    async def test_a_follow_up_keeps_the_subject_and_the_period(self) -> None:
        await self.ask(f"Contas a pagar {MONTH}")
        done = await self.ask("e as canceladas?")
        self.assertEqual([one.get("situacao") for one in self.sent("/contas/pagar")], [None, 5])
        self.assertEqual(self.sent("/contas/pagar")[1]["dataVencimentoInicial"], "2026-12-01")
        self.assertIn(["Aproveitado da pergunta anterior", "período"], done.whole.detail["criterios"])

    async def test_a_partial_list_is_never_a_total(self) -> None:
        self.bling.answers["/contas/receber"] = lambda sent: {
            "data": [owed(sent["pagina"], "2026-12-10", 1)], "_meta": {"has_more": True},
        }  # fmt: skip
        self.replace(erp_reader, "MOST_PAGES", 2)
        with patch.object(erp_reader.ErpReader.every, "__defaults__", (2,)):
            done = await self.ask(f"Contas a receber {MONTH}")
        self.assertTrue(done.whole.body.startswith("Leitura incompleta: ao menos 2 contas"))
        self.assertTrue(any("Não use como total" in one for one in done.whole.detail["avisos"]))

    async def test_a_record_outside_of_what_was_asked_stops_everything(self) -> None:
        for wrong in (owed(1, "2025-01-01", 1), owed(1, "2026-12-10", 1, 5)):
            self.bling.answers["/contas/receber"] = [wrong]
            with self.assertRaises(QueryFailed):
                await self.ask(f"Contas a receber em aberto {MONTH}")

    async def test_sales_and_receipts_stay_apart(self) -> None:
        total = AsyncMock()
        total.return_value.completo, total.return_value.quantidade, total.return_value.valor = True, 3, 900
        total.return_value.criterios.situacoes, total.return_value.regra.versao = ["Atendido"], 4
        total.return_value.regra.substituida, total.return_value.situacoes_desconhecidas = False, 2
        self.replace(erp_answers, "total_of", total)
        self.bling.answers["/contas/receber"] = [owed(1, "2026-12-10", 500, 2), owed(2, "2026-12-11", 80, 3)]
        done = await self.ask(f"Panorama de vendas x recebimentos {MONTH}")
        self.assertIn("Vendas: 3 pedidos, R$ 900,00. Recebidas por inteiro: 1 conta, R$ 500,00.", done.whole.body)
        self.assertIn("1 conta de R$ 80,00 no valor inteiro", done.whole.body)
        self.assertTrue(any("2 pedidos têm uma situação" in one for one in done.whole.detail["avisos"]))
        self.assertEqual(done.whole.needs, (Permission.VIEW_REVENUE, Permission.VIEW_FINANCE))
        self.assertEqual(done.whole.proof.rules, 4)


class FiscalTests(ErpChatCase):
    async def test_notes_that_need_care_come_from_the_three_lists(self) -> None:
        self.bling.answers["/nfe"] = lambda sent: [note(1, 4), note(2, 5)] if sent["tipo"] == "1" else [note(3, 9)]
        self.bling.answers["/nfce"] = [note(4, 1), note(5, 77)]
        done = await self.ask(f"Quais documentos fiscais pedem atenção {MONTH}?")
        self.assertIn("3 notas pedem atenção: de saída, 1 (Rejeitada: 1); de entrada, 1 (Denegada: 1)", done.whole.body)
        self.assertTrue(any("não descreve" in one for one in done.whole.detail["avisos"]))
        self.assertNotIn("9" * 44, repr(done))
        self.assertNotIn(PERSON, repr(done))  # esta resposta não precisa de nomes, e não os lê

    async def test_a_state_and_a_side_become_filters(self) -> None:
        self.bling.answers["/nfe"] = [note(1, 4)]
        done = await self.ask(f"Notas fiscais de saída rejeitadas {MONTH}")
        self.assertIn("1 NF-e rejeitada.", done.whole.body)
        self.assertEqual([(one["tipo"], one["situacao"]) for one in self.sent("/nfe")], [("1", 4)])

    async def test_the_side_is_the_one_that_was_said(self) -> None:
        for message, sides in (
            (f"Notas fiscais de entrada emitidas {MONTH}", ["0"]),
            (f"Notas fiscais de entrada e de saída {MONTH}", ["1", "0"]),
            (f"Notas fiscais emitidas {MONTH}", ["1"]), (f"Notas fiscais recebidas {MONTH}", ["0"]),
            (f"Notas fiscais emitidas e recebidas {MONTH}", ["1", "0"]),
            (f"Notas fiscais recebidas emitidas {MONTH}", []),  # uma delas é a data: a pessoa é perguntada
        ):  # fmt: skip
            with self.subTest(message):
                self.before = Before()
                self.bling.asked.clear()
                await self.ask(message)
                self.assertEqual([one["tipo"] for one in self.sent("/nfe")], sides)

    async def test_issued_in_a_follow_up_does_not_change_the_side(self) -> None:
        await self.ask("Notas fiscais de entrada emitidas em novembro de 2026")
        done = await self.ask("E as emitidas em outubro de 2026?", continua=True)
        self.assertEqual((done.whole.kind, len(self.sent("/nfe"))), (Kind.CLARIFY, 1))
        await self.ask("As de entrada em outubro de 2026", continua=True)
        await self.ask("E as de saída?", continua=True)
        self.assertEqual([one["tipo"] for one in self.sent("/nfe")], ["0", "0", "1"])

    async def test_an_invoice_is_not_every_kind_of_note(self) -> None:
        done = await self.ask("Quantas notas fiscais rejeitadas em dezembro de 2026?")
        self.assertIn("0 NF-e rejeitadas.", done.whole.body)
        self.assertTrue(any("NFC-e" in one and "NFS-e" in one for one in done.whole.detail["avisos"]))

    async def test_care_over_a_list_that_is_not_whole_says_at_least(self) -> None:
        self.bling.answers["/nfce"] = lambda sent: {"data": [note(sent["pagina"], 4)], "_meta": {"has_more": True}}
        done = await self.ask(f"Quais documentos fiscais pedem atenção {MONTH}?")
        self.assertTrue(done.whole.body.startswith("Leitura incompleta: ao menos 20 notas pedem"), done.whole.body)

    async def test_a_note_of_the_other_side_stops_the_reading(self) -> None:
        self.bling.answers["/nfe"] = [note(1, 5) | {"tipo": 0}]
        with self.assertRaises(QueryFailed):
            await self.ask(f"Notas fiscais de saída {MONTH}")

    async def test_the_consumer_note_has_its_own_list(self) -> None:
        self.bling.answers["/nfce"] = [note(1, 2)]
        done = await self.ask(f"NFC-e canceladas {MONTH}")
        self.assertIn("1 NFC-e cancelada.", done.whole.body)


class PurchaseTests(ErpChatCase):
    def setUp(self) -> None:
        super().setUp()
        self.bling.answers |= {
            "/situacoes/modulos": MODULES, TRANSITIONS: STEPS,
            "/contatos": lambda sent: [{"id": n, "nome": f"Fornecedor Fictício {n}"} for n in sent["idsContatos"]],
        }  # fmt: skip

    async def test_pending_orders_use_the_names_of_the_account(self) -> None:
        self.bling.answers["/pedidos/compras"] = [
            bought(1, 8, 100), bought(2, 8, 50, expected="2027-01-05"), bought(3, 9, 70, 2), bought(4, 9, 30, 4),
        ]  # fmt: skip
        done = await self.ask(f"Pedidos de compra pendentes {MONTH}")
        self.assertIn("2 pedidos de compra pendentes, somando R$ 150,00. 1 passou da data prevista.", done.whole.body)
        self.assertTrue(any("Na alfândega" in one for one in done.whole.detail["avisos"]))
        self.assertEqual(done.table["linhas"][0][:2], ["1", "Fornecedor Fictício 8"])
        self.assertEqual(self.sent(TRANSITIONS), [{"idModuloSistema": 99}])

    async def test_late_orders_are_only_the_late_ones(self) -> None:
        self.bling.answers["/pedidos/compras"] = [bought(1, 8, 100), bought(2, 8, 50, expected="2027-01-05")]
        done = await self.ask(f"Compras atrasadas {MONTH}")
        self.assertIn("1 pedido de compra atrasado, somando R$ 100,00.", done.whole.body)
        self.assertEqual(len(done.table["linhas"]), 1)

    async def test_without_the_contacts_the_orders_still_answer(self) -> None:
        self.bling.enabled = frozenset({Data.PURCHASES})
        self.bling.answers["/pedidos/compras"] = [bought(1, 8, 100)]
        done = await self.ask(f"Pedidos de compra {MONTH}")
        self.assertIs(done.whole.kind, Kind.LOOKUP, done.whole.body)
        self.assertEqual(done.table["linhas"][0][1], "Fornecedor 8")
        self.assertTrue(any("contatos não está ligada" in one for one in done.whole.detail["avisos"]))

    async def test_orders_that_cannot_be_compared_are_not_no_orders(self) -> None:
        self.bling.answers["/pedidos/compras"] = [bought(1, 0, 100)]
        done = await self.ask(f"Quais os maiores fornecedores {MONTH}?")
        self.assertNotIn("Não encontrei compras", done.whole.body)
        self.bling.answers["/pedidos/compras"] = [bought(1, 8, 100, 77)]
        self.before = Before()
        done = await self.ask(f"Quais os maiores fornecedores {MONTH}?")
        self.assertTrue(any("podem estar cancelados" in one for one in done.whole.detail["avisos"]))

    async def test_without_the_names_nothing_is_called_pending(self) -> None:
        self.bling.answers |= {"/pedidos/compras": [bought(1, 8, 100)], "/situacoes/modulos": MODULES[:1]}
        done = await self.ask(f"Pedidos de compra pendentes {MONTH}")
        self.assertIs(done.whole.kind, Kind.REFUSED)
        self.assertIn("não sei dizer quais pedidos estão pendentes", done.whole.body)

    async def test_suppliers_are_ranked_without_cancelled_orders(self) -> None:
        self.bling.answers["/pedidos/compras"] = [
            bought(1, 8, 100), bought(2, 9, 250), bought(3, 8, 200), bought(4, 9, 999, 3), bought(5, 0, 5),
        ]  # fmt: skip
        done = await self.ask(f"Quais os maiores fornecedores {MONTH}?")
        self.assertIn("comprou de 2 fornecedores, somando R$ 550,00. O maior soma R$ 300,00, 55%", done.whole.body)
        self.assertEqual([row[1] for row in done.table["linhas"]], ["Fornecedor Fictício 8", "Fornecedor Fictício 9"])

    async def test_a_name_that_was_not_asked_is_refused(self) -> None:
        self.bling.answers |= {"/pedidos/compras": [bought(1, 8, 100)], "/contatos": [{"id": 77, "nome": PERSON}]}
        with self.assertRaises(QueryFailed):
            await self.ask(f"Pedidos de compra {MONTH}")


class StockAndSalesTests(ErpChatCase):
    def setUp(self) -> None:
        super().setUp()
        self.replace(erp_answers, "sold_of", AsyncMock(side_effect=self.sales))
        self.lines = [("1", 46), ("2", 23), ("3", 5)]
        self.gap = None
        self.products.listed = self.products.listed[:1]
        for product, amount in (("1", "20"), ("2", "100")):
            self.products.put(product, "10", amount)

    async def sales(self, use, source, spans, spend, planned):
        await spend()
        found = {
            one: erp_answers.Sold(one, f"00{one}", f"Peça fictícia {one}", erp_answers.Decimal(number), None)
            for one, number in self.lines
        }
        return (erp_answers.Period(*spans[0], found, self.gap),), planned

    async def test_what_to_buy_is_a_plain_calculation(self) -> None:
        done = await self.ask(f"O que preciso comprar para 30 dias, pelas vendas {MONTH}?")
        # 46 em 23 dias são 2 por dia: 60 para 30 dias, menos os 20 que há.
        self.assertIsNotNone(done.table, done.whole.body)
        self.assertEqual(done.table["linhas"], [["001", "Peça fictícia 1", "2", "20", "10", "40"]])
        self.assertIn("1 produto dura menos de 30 dias", done.whole.body)
        self.assertTrue(any("1 produto vendido não tem saldo conhecido" in one for one in done.whole.detail["avisos"]))
        self.assertTrue(done.whole.detail["simulada"])
        self.assertEqual(done.whole.needs, (Permission.VIEW_REVENUE, Permission.VIEW_STOCK))
        self.assertEqual(done.whole.proof.deposits, self.scope)

    async def test_the_days_are_asked_and_the_answer_completes_the_question(self) -> None:
        asked = await self.ask(f"O que vende bem e está acabando {MONTH}?")
        self.assertIs(asked.whole.kind, Kind.CLARIFY)
        self.assertIn("Para quantos dias", asked.whole.body)
        waiting = self.before
        for answer in ("para 15 dias", "15 dias", "15"):
            with self.subTest(answer):
                self.before = waiting
                done = await self.ask(answer)
                self.assertIs(done.whole.kind, Kind.LOOKUP, done.whole.body)
                self.assertIn(["Estoque precisa durar", "15 dias"], done.whole.detail["criterios"])

    async def test_a_repeating_decimal_does_not_ask_for_one_more(self) -> None:
        self.lines = [("1", 50)]
        for balance, rows in (("50", None), ("0", "50")):
            with self.subTest(balance):
                self.before = Before()
                self.products.put("1", "10", balance)
                done = await self.ask("O que preciso comprar para 30 dias de 24/11/2026 a 23/12/2026?")
                self.assertEqual(done.table and done.table["linhas"][0][-1], rows, done.whole.body)

    async def test_days_that_did_not_come_yet_do_not_slow_the_pace(self) -> None:
        self.lines = [("1", 48)]
        done = await self.ask("O que preciso comprar para 30 dias em dezembro de 2026?")
        self.assertEqual(done.table["linhas"][0][2], "2")  # 48 em 24 dias, e não em 31
        self.assertTrue(any("vai além de hoje" in one for one in done.whole.detail["avisos"]))
        self.assertIn(["Vendas", "entre 01/12/2026 e 24/12/2026"], done.whole.detail["criterios"])

    async def test_a_slow_product_does_not_sell_zero(self) -> None:
        self.lines = [("1", "0.1")]
        self.products.put("1", "10", "0")
        done = await self.ask(f"O que preciso comprar para 30 dias {MONTH}?")
        self.assertEqual(done.table["linhas"][0][2], "menos de 0,01")

    async def test_an_unknown_balance_is_never_enough(self) -> None:
        message = f"O que preciso comprar para 30 dias {MONTH}?"
        self.products.stock.clear()
        self.assertIn("Não consegui o saldo de nenhum", (await self.ask(message)).whole.body)
        self.products.put("2", "10", "100")
        self.before = Before()
        done = await self.ask(message)
        self.assertIn("nenhum dos 1 produtos com saldo conhecido", done.whole.body)
        self.gap, self.before = "Faltou uma página.", Before()
        done = await self.ask(message)
        self.assertTrue(any("Vendas incompletas" in one for one in done.whole.detail["avisos"]))
        self.assertIn("não dá para dizer que o estoque dura", done.whole.body)
        self.assertNotIn("nenhum dos", done.whole.body)

    async def test_without_a_source_it_says_so(self) -> None:
        self.sold = None
        done = await self.ask(f"O que preciso comprar para 30 dias {MONTH}?")
        self.assertIs(done.whole.kind, Kind.REFUSED)
        self.assertEqual(done.whole.body, tools.NO_SALES)


class OtherModulesTests(ErpChatCase):
    async def test_the_plain_lists(self) -> None:
        self.bling.answers |= {
            "/categorias/produtos": [{"id": 1, "descricao": "Borrachas"}],
            "/grupos-produtos": [{"id": 1, "nome": "Vedação"}],
            "/depositos": [{"id": 1, "descricao": "Galpão", "padrao": True, "desconsiderarSaldo": False}],
            "/logisticas": [{"id": 1, "descricao": "Entrega fictícia", "situacao": "H"}],
        }
        for message, text, row in (
            ("Quais são as categorias de produtos?", "1 categoria.", ["Borrachas"]),
            ("Liste os grupos de produtos", "1 grupo de produtos.", ["Vedação", None]),
            ("Quais depósitos temos?", "1 depósito.", ["Galpão", "Sim", "Não"]),
            ("Mostre as logísticas", "1 logística.", ["Entrega fictícia", None, "H"]),
        ):
            with self.subTest(message):
                self.before = Before()
                done = await self.ask(message)
                self.assertEqual((done.whole.body, done.table["linhas"]), (text, [row]))

    async def test_proposals_go_by_the_name_of_the_state(self) -> None:
        self.bling.answers["/propostas-comerciais"] = [
            {"id": 1, "numero": 3, "data": "2026-12-02", "situacao": "Aprovado", "total": 40}
        ]
        done = await self.ask(f"Propostas aprovadas {MONTH}")
        self.assertIn("1 proposta na situação “Aprovado”, somando R$ 40,00", done.whole.body)
        self.assertEqual(self.sent("/propostas-comerciais")[0]["situacao"], "Aprovado")
        self.bling.answers["/propostas-comerciais"].append(
            {"id": 2, "numero": 4, "data": "2026-12-02", "situacao": "Aprovado", "total": None}
        )
        self.before = Before()
        done = await self.ask(f"Propostas aprovadas {MONTH}")
        self.assertTrue(any("1 proposta veio sem total" in one for one in done.whole.detail["avisos"]))

    async def test_a_contact_shows_only_who_it_is(self) -> None:
        self.bling.answers["/contatos"] = [
            {"id": 1, "nome": PERSON, "codigo": "C1", "situacao": "A", "numeroDocumento": SECRET, "telefone": "0"},
            {"id": 2, "nome": "Excluído", "situacao": "E"},
        ]
        done = await self.ask("Procure o contato “Fictício da Silva”")
        self.assertEqual(done.table["linhas"], [[PERSON, "C1", "Ativo"]])
        self.assertNotIn(SECRET, repr(done))
        self.assertEqual(self.sent("/contatos"), [{"criterio": 1, "pesquisa": "Fictício da Silva"}])
        self.assertTrue(any("não separa clientes de fornecedores" in one for one in done.whole.detail["avisos"]))
        unclear = await self.ask("Quais clientes chamados Silva temos?")  # onde termina o nome?
        self.assertIs(unclear.whole.kind, Kind.CLARIFY)
        asked = await self.ask("Quais clientes?")
        self.assertIs(asked.whole.kind, Kind.CLARIFY)
        self.assertEqual(len(self.sent("/contatos")), 1)

    async def test_what_only_the_rest_api_has_says_what_is_missing(self) -> None:
        for message in (
            "Quais são os vendedores?", f"Extrato de caixa {MONTH}", f"Contratos {MONTH}", "Formas de pagamento",
            f"Notas de serviço {MONTH}", f"Ordens de serviço {MONTH}", "Ordens de produção", "Canais de venda",
            "Listas de preços",
        ):  # fmt: skip
            with self.subTest(message):
                self.before = Before()
                done = await self.ask(message)
                self.assertEqual((done.whole.kind, done.whole.body), (Kind.REFUSED, erp_reader.NO_REST))
        self.assertEqual(self.bling.asked, [])

    async def test_with_the_rest_api_the_same_questions_are_answered(self) -> None:
        rows = {
            "/vendedores": {"id": 1, "contato": {"nome": PERSON}, "descontoLimite": 5},
            "/caixas": {"id": 1, "data": "2026-12-02", "descricao": "Taxa", "debCred": "D", "valor": 3},
            "/contratos": {"id": 1, "numero": 2, "data": "2020-01-01", "valor": 3, "descricao": "Aluguel"},
            "/nfse": {"id": 1, "numero": "2", "dataEmissao": "2026-12-02", "situacao": 1, "valor": 3},
            "/ordens/servico": {"id": 1, "numero": 2, "data": "2026-12-02", "total": 3},
            "/ordens-producao": {"id": 1, "numero": 2, "situacao": {"nome": "Aberta"}},
            "/canais-venda": {"id": 1, "descricao": "Balcão", "tipo": "Loja"},
            "/formas-pagamentos": {"id": 1, "descricao": "Dinheiro", "situacao": 1},
            "/listas-precos": {"id": 1, "nome": "Atacado"},
        }

        def answer(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual((request.method, request.url.host), ("GET", "api.bling.com.br"))
            path = request.url.path.removeprefix("/Api/v3")
            first = request.url.params.get("pagina", "1") == "1"
            return httpx2.Response(200, json={"data": [rows[path]] if first else []})

        self.bling.gateway = BlingRest(AsyncMock(return_value="ficticio"), httpx2.MockTransport(answer))
        for message, text in (
            ("Quais são os vendedores?", "1 vendedor."), (f"Extrato de caixa {MONTH}", "1 lançamento."),
            (f"Contratos {MONTH}", "1 contrato."),
            (f"Notas de serviço {MONTH}", "1 nota de serviço. Emitida: 1, R$ 3,00."),
            (f"Ordens de serviço {MONTH}", "1 ordem de serviço."), ("Ordens de produção", "1 ordem de produção."),
            ("Canais de venda", "1 canal de venda."), ("Formas de pagamento", "1 forma de pagamento."),
            ("Listas de preços", "1 lista de preços."),
        ):  # fmt: skip
            with self.subTest(message):
                self.before = Before()
                done = await self.ask(message)
                self.assertEqual((done.whole.kind, done.whole.body), (Kind.LOOKUP, text))

    async def test_what_was_undone_is_never_added_to_what_is_worth(self) -> None:
        rows = [
            {"id": 1, "dataEmissao": "2026-12-02", "situacao": 1, "valor": 100},
            {"id": 2, "dataEmissao": "2026-12-03", "situacao": 3, "valor": 900},
        ]
        answer = httpx2.MockTransport(
            lambda request: httpx2.Response(200, json={"data": rows if request.url.params["pagina"] == "1" else []})
        )
        self.bling.gateway = BlingRest(AsyncMock(return_value="ficticio"), answer)
        done = await self.ask("Qual o total das notas de serviço de dezembro de 2026?")
        self.assertEqual(done.whole.body, "2 notas de serviço. Emitida: 1, R$ 100,00; Cancelada: 1, R$ 900,00.")
        self.bling.answers["/propostas-comerciais"] = [
            {"id": 1, "data": "2026-12-02", "situacao": "Aprovado", "total": 100},
            {"id": 2, "data": "2026-12-03", "situacao": "Não aprovado", "total": 900},
        ]
        self.before = Before()
        done = await self.ask("Qual o total das propostas de dezembro de 2026?")
        self.assertIn("2 propostas. Aprovado: 1, R$ 100,00; Não aprovado: 1, R$ 900,00.", done.whole.body)

    def test_every_list_by_period_says_which_date(self) -> None:
        for topic, about in erp_answers._PLAIN.items():
            self.assertEqual(about.dates is None, about.dated is None, topic)


class ClosedWorldTests(ErpChatCase):
    async def test_what_nobody_understood_becomes_a_question(self) -> None:
        for message in (
            f"Contas a pagar do fornecedor Acme {MONTH}", f"Contas a receber e contas a pagar {MONTH}",
            f"Contas a pagar vencidas e canceladas {MONTH}", f"Notas fiscais acima de 500 reais {MONTH}",
            "Contas a pagar", f"Contas a pagar, digo, a receber {MONTH}",
            f"Quantas peças compramos {MONTH}?", f"Quais produtos compramos {MONTH}?",
            f"Pedidos de compra por produto {MONTH}", f"Pedidos de compra por loja {MONTH}",
            "Quantos produtos temos por categoria?",
        ):  # fmt: skip
            with self.subTest(message):
                self.before = Before()
                done = await self.ask(message)
                self.assertIs(done.whole.kind, Kind.CLARIFY, done.whole.body)
        self.assertEqual(self.bling.asked, [])

    async def test_a_list_without_a_period_does_not_ignore_one(self) -> None:
        for topic, about in erp.ABOUT.items():
            if about.span is erp.Span.NONE and topic is not Topic.CONTACTS:
                with self.subTest(topic):
                    self.before = Before()
                    done = await self.ask(f"{about.label} de dezembro de 2026")
                    self.assertIs(done.whole.kind, Kind.CLARIFY, done.whole.body)
        self.before = Before()
        self.assertIs((await self.ask("Procure o cliente “Maria” de ontem")).whole.kind, Kind.CLARIFY)
        self.assertEqual(self.bling.asked, [])
        self.assertIsNone(erp.read("Quais as comissões de dezembro de 2026?").topic)

    async def test_a_document_may_answer_what_only_the_rest_api_has(self) -> None:
        allowed = tools.offered(await self.use.access(), self.products, self.sold, True, True)
        for message, kept in (("Quais são as formas de pagamento da loja?", True), (f"Contas a pagar {MONTH}", False)):
            names = [one.name for one in tools.narrowed(allowed, message, Before())]
            self.assertEqual(tools.LIBRARY in names, kept, message)

    async def test_a_period_it_cannot_read_is_asked_again_in_full(self) -> None:
        for when in ("nos últimos 30 dias", "desde 01/12/2026", "até 07/12/2026"):
            with self.subTest(when):
                self.before = Before()
                done = await self.ask(f"Contas a receber {when}")
                self.assertEqual((done.whole.kind, done.whole.body), (Kind.CLARIFY, tools.ROLLING))
                self.assertIsNone(self.before.lookup)
        self.assertEqual(self.bling.asked, [])

    async def test_another_subject_from_the_model_is_not_followed(self) -> None:
        for wrong in (
            {"assunto": "contas_a_pagar"}, {"data_final": "2026-12-22"}, {"assunto": "excluir_tudo"},
            {"periodo": "hoje"},
        ):  # fmt: skip
            with self.subTest(wrong):
                self.before = Before()
                done = await self.ask(f"Contas a receber {MONTH}", **wrong)
                self.assertIs(done.whole.kind, Kind.CLARIFY)
        self.assertEqual(self.bling.asked, [])

    async def test_a_unit_is_refused_and_not_ignored(self) -> None:
        done = await self.ask(f"Contas a receber da loja Centro {MONTH}")
        self.assertIn(done.whole.kind, (Kind.REFUSED, Kind.CLARIFY))
        done = await self.ask(f"Contas a receber {MONTH}", unidade="Centro")
        self.assertEqual((done.whole.kind, done.whole.body), (Kind.REFUSED, tools.UNIT_NOT_SEPARATED))
        self.assertEqual(self.bling.asked, [])

    async def test_only_the_subject_that_was_read_costs_text(self) -> None:
        await self.ask(f"Contas a receber {MONTH}")
        self.assertEqual(self.proposed, ERP)
        self.assertEqual(self.names, [tools.GUIDE, ERP])
        allowed = tools.offered(await self.use.access(), self.products, self.sold, False, True)
        (spec,) = [one for one in tools.narrowed(allowed, "Contas a receber", Before()) if one.name == ERP]
        self.assertEqual(spec.parameters["properties"]["assunto"]["enum"], ["contas_a_receber"])
        for other in ("Pedidos de hoje", "Bom dia", "Tem borracha em estoque?", "Total de vendas de ontem"):
            self.assertNotIn(ERP, [one.name for one in tools.narrowed(allowed, other, Before())], other)

    async def test_an_old_lookup_that_was_tampered_with_is_nothing(self) -> None:
        bills = {"assunto": "contas_a_pagar"}
        for wrong in (
            {"assunto": 1}, {"outro": "x"}, ["assunto"], bills | {"nome": "x" * 61}, {}, {"assunto": "xyz"},
            bills | {"situacao": "xyz"}, bills | {"tipo": "xyz"}, bills | {"data": "xyz"}, bills | {"prazo": "dez"},
        ):  # fmt: skip
            self.assertIsNone(recall({"ferramenta": ERP, "bling": wrong}), wrong)
        self.assertIsNone(recall({"ferramenta": ERP}))
        good = Lookup(ERP, erp=(("assunto", "contatos"), ("nome", PERSON)))
        self.assertEqual(recall(good.stored()), good)
        self.assertNotIn(PERSON, good.summary())


class AccessTests(ErpChatCase):
    async def test_only_the_owner_is_offered_the_sensitive_subjects(self) -> None:
        def offered(role: Role, extras: Sequence[Permission] = ()) -> set[str]:
            access = Access(WHO.user_id, WHO.company_id, role, frozenset({uuid.uuid4()}), frozenset(extras))
            specs = [one for one in tools.offered(access, None, None, False, True) if one.name == ERP]
            return set(specs[0].parameters["properties"]["assunto"]["enum"]) if specs else set()

        self.assertEqual(offered(Role.OWNER), {one.value for one in Topic})
        sensitive = {
            topic.value for topic, about in erp.ABOUT.items()
            if {*about.needs} & {
                Permission.VIEW_FINANCE, Permission.VIEW_FISCAL, Permission.VIEW_CUSTOMERS, Permission.VIEW_PURCHASES,
                Permission.VIEW_COMMISSIONS,
            }
        }  # fmt: skip
        for role in Role:
            if role is not Role.OWNER:
                self.assertFalse(offered(role, list(Permission)) & sensitive, role)
        self.assertEqual(offered(Role.SELLER), set())
        self.assertEqual(offered(Role.MANAGER), set())

    async def test_a_permission_lost_while_the_model_wrote_is_refused(self) -> None:
        access = await self.use.access()
        self.use.role = Role.ADMIN
        with patch.object(self.use, "access", AsyncMock(side_effect=[access, *[await self.use.access()] * 9])):
            done = await self.ask(f"Contas a receber {MONTH}")
        self.assertIs(done.whole.kind, Kind.REFUSED)
        self.assertEqual(self.bling.asked, [])

    async def test_a_permission_lost_between_two_pages_stops_the_reading(self) -> None:
        def answer(sent):
            self.use.role = Role.ADMIN
            return {"data": [owed(sent["pagina"], "2026-12-10", 1)], "_meta": {"has_more": True}}

        self.bling.answers["/contas/receber"] = answer
        with self.assertRaises(tools.AccessDenied):
            await self.ask(f"Contas a receber {MONTH}")
        self.assertEqual(len(self.bling.asked), 1)

    async def test_every_proof_fits_where_it_is_kept(self) -> None:
        for topic, about in erp.ABOUT.items():
            needs = [*about.needs, *([Permission.VIEW_CUSTOMERS] if topic in erp_answers.WITH_NAMES else [])]
            self.assertLessEqual(len("+".join(dict.fromkeys(needs))), 40, topic)

    async def test_off_means_off(self) -> None:
        self.on = False
        allowed = tools.offered(await self.use.access(), None, None)
        self.assertNotIn(ERP, [one.name for one in allowed])
        proposed = {"assunto": "contas_a_receber", "continua": False, "unidade": None}
        asked = tools.Asked(self.use, WHO, "Contas a receber de hoje", None, NOW)
        self.assertEqual((await tools.run(ERP, proposed, asked)).whole.body, erp_reader.NOT_ON)

    async def test_a_module_that_is_not_on_is_not_called(self) -> None:
        self.bling.enabled = frozenset({Data.FISCAL})
        done = await self.ask(f"Contas a receber {MONTH}")
        self.assertEqual((done.whole.kind, done.whole.body), (Kind.REFUSED, erp_reader.NOT_ON))
        self.assertEqual(self.bling.asked, [])


class SpanTests(unittest.TestCase):
    def test_every_way_of_saying_a_period_leaves_nothing_unknown(self) -> None:
        for when in (
            "entre 1 e 7 de dezembro de 2026", "de 1 a 7 de dezembro de 2026", "entre 01/12/2026 e 07/12/2026",
            "em dezembro de 2026", "de 01/12/2026 até 07/12/2026", "no dia 01/12/2026", "de ontem", "deste mês",
            "na semana passada", "do mês passado", "de hoje",
        ):  # fmt: skip
            for what in ("Contas a receber", "Notas fiscais rejeitadas", "Pedidos de compra pendentes"):
                with self.subTest(f"{what} {when}"):
                    self.assertEqual(erp.read(f"{what} {when}").unknown, ())
        self.assertIn("entre", erp.read("Contas a receber entre lojas").unknown)

    def test_the_owner_question_of_the_issue_is_understood(self) -> None:
        for message, topic in (
            ("O que está acabando?", Topic.RUNNING_OUT), ("O que devo comprar?", Topic.BUY),
            ("Quais compras estão pendentes?", Topic.PENDING), ("Notas fiscais com problema", Topic.ATTENTION),
            ("De quem compramos mais?", Topic.SUPPLIERS), ("Quanto vendemos e quanto recebemos?", Topic.COMPARED),
            ("O que temos a pagar?", Topic.PAYABLE),
        ):  # fmt: skip
            with self.subTest(message):
                read = erp.read(message)
                self.assertTrue(read.topic is topic and read.clear, read)
        self.assertEqual(erp.read("O que temos a pagar?").state, "abertas")


if __name__ == "__main__":
    unittest.main()
