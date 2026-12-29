"""O caminho inteiro de uma sugestão, com tudo de verdade menos o Bling: entrada, fila, worker, conexão e ritmo.

Duas empresas fictícias, cada uma na própria conta. Só o catálogo de estoque é inventado: o contrato dele no Bling ainda
não foi comprovado (docs/PRODUCTS.md).
"""

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from decimal import Decimal
from unittest.mock import patch

import httpx2
import test_session_routes  # pelo módulo: importar a classe repetiria os testes dela
from access_support import DAVI, identity
from app_support import app
from bling_support import text_result, transition
from offer_support import CONTENT
from pos_support import message, signed
from product_support import SimulatedProducts
from sale_support import IntakeTestCase
from session_support import ANA, SETTINGS, A, B
from test_bling_journey import TwoAccounts
from test_links import LinkTestCase
from test_session_routes import SETTINGS_BLING, Browser, SessionRouteTestCase

from app.config import PosSettings, WorkerDatabase
from app.integrations.codes import Connector
from app.offers import rules
from app.offers.settings import Mode, set_mode
from app.pos.intake import register_source
from app.pos.worker import offer_evaluator, pos_projection, service_connections

OPEN, DONE, CANCELLED = 6, 9, 12
STATUSES = [(OPEN, "Em aberto"), (DONE, "Atendido"), (CANCELLED, "Cancelado")]
X, Y, OTHER = "31", "32", "99"
SECRETS = {A: "segredo-ficticio-da-conta-a", B: "segredo-ficticio-da-conta-b"}
OWNERS = {A: ANA, B: DAVI}


def order(number: int, seller: int, store: int, *products: str, status: int = OPEN, quantity: int = 1) -> dict:
    """O pedido como a conta o guarda. Com um cliente, para provar que ele não vai adiante."""
    return {
        "id": number,
        "numero": 9000 + number,
        "total": 10.5 * quantity * len(products),
        "situacao": {"id": status, "valor": 1},
        "contato": {"id": 1, "nome": "Cliente Fictício da Silva"},
        "loja": {"id": store},
        "vendedor": {"id": seller},
        "itens": [
            {
                "codigo": f"COD-{product}",
                "descricao": f"Peça fictícia {product}",
                "quantidade": quantity,
                "valor": 10.5,
                "produto": {"id": int(product)},
            }
            for product in products
        ],
    }


class StoreBling(TwoAccounts):
    """As contas têm vendas, demoram a responder e podem pedir uma pausa."""

    def __init__(self) -> None:
        super().__init__()
        self.sales: dict[tuple[int, int], dict] = {}
        self.log: list[tuple[float, int, str]] = []  # quando, conta e ferramenta de cada consulta que chegou
        self.limit_at: dict[int, float] = {}  # na consulta de número N, um 429 pedindo tantos segundos
        self.paused_at: float | None = None
        self.hooks: dict[str, Callable[[], object]] = {}  # o que muda enquanto o Bling atende, uma vez, por ferramenta
        self.begun: list[float] = []  # quando cada consulta começou, antes de chegar à ferramenta
        self.results["listStatusModuleTransitions"] = text_result(
            {"data": [transition(STATUSES[0], status) for status in STATUSES[1:]]}
        )

    def put(self, account: int, *orders: dict) -> None:
        for one in orders:
            self.sales[account, one["id"]] = one

    def mcp(self, request: httpx2.Request) -> httpx2.Response:
        if b'"initialize"' in request.content:
            self.begun.append(time.monotonic())
        if b"tools/call" not in request.content:
            return super().mcp(request)
        account = int(request.headers["authorization"].rpartition("-")[2])
        call = httpx2.Response(200, content=request.content).json()["params"]
        self.log.append((time.monotonic(), account, call["name"]))
        if hook := self.hooks.pop(call["name"], None):
            hook()
        if (seconds := self.limit_at.pop(len(self.log), None)) is not None:
            self.paused_at = time.monotonic()
            return httpx2.Response(429, headers={"retry-after": str(seconds)})
        if call["name"] == "getSalesOrder":
            self.results["getSalesOrder"] = self._sale(account, call["arguments"]["idPedidoVenda"])
        return super().mcp(request)

    def _sale(self, account: int, number: int) -> dict:
        found = self.sales.get((account, number))
        if found is None:
            return {"content": [{"type": "text", "text": "RESOURCE_NOT_FOUND"}], "isError": True}
        return text_result({"data": found})


@dataclass(frozen=True)
class Seller:
    person: uuid.UUID
    unit: uuid.UUID
    code: int  # do vendedor no Bling
    store: int
    session: str
    computer: uuid.UUID


class StoreTestCase(SessionRouteTestCase):
    learned_rules = False  # as regras nascidas das vendas passadas valem?
    _owner = test_session_routes.ConnectionOwnerTests
    address, answer, task = _owner.address, _owner.answer, _owner.task
    store, person = LinkTestCase.store, LinkTestCase.person
    computer, present = LinkTestCase.computer, LinkTestCase.present
    work, jobs, event, events = IntakeTestCase.work, IntakeTestCase.jobs, IntakeTestCase.event, IntakeTestCase.events
    publish_rules = IntakeTestCase.publish_rules

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.fake, self.products = StoreBling(), SimulatedProducts()
        self.accounts, self.sources = {A: 7, B: 9}, {}
        self.connections.transport = self.fake.transport()
        for name, value in (
            ("product_source", self.products),
            ("pos", PosSettings(_env_file=None, events=True, offers=True, learned=self.learned_rules)),
            ("bling_keys", SETTINGS_BLING.keys()),
        ):
            changed = patch.object(app.state, name, value)
            changed.start()
            self.addCleanup(changed.stop)
        for company in (A, B):
            await self.connect(company)
            self.publish_rules(company, OWNERS[company])
        self.projection = self.new_worker()

    def new_worker(self):
        """Como outro processo: conexões, banco e avaliação próprios."""
        database = self.open(WorkerDatabase)
        connections = service_connections(database, SETTINGS, SETTINGS_BLING)
        connections.transport = self.fake.transport()
        self.addAsyncCleanup(connections.close)
        self.service = connections
        self.evaluator = offer_evaluator(
            database, SETTINGS, connections, self.products, live=True, learned=self.learned_rules
        )
        return pos_projection(database, connections, self.evaluator)

    async def page(self, person, company=A) -> Browser:
        return Browser(self.http, await self.enter(person, company))

    async def connect(self, company) -> None:
        """Conecta, ou conecta de novo, e cadastra o endereço dos avisos para a conexão nova."""
        self.fake.next_account = self.accounts[company]
        tab = await self.page(OWNERS[company], company)
        if self.query("SELECT 1 FROM bling_connections WHERE company_id = %s AND status::text = 'active'", company):
            # Sem desligar antes, o acesso que ainda vale seria usado, e a conta não mudaria.
            self.assertEqual((await tab.post("/auth/bling/disconnect")).status_code, 200)
        self.assertEqual((await tab.post("/auth/bling/connect")).status_code, 202)
        await self.answer(await self.address(tab))
        await self.task(company)
        who = identity(OWNERS[company], company)
        self.sources[company] = await register_source(
            self.database, SETTINGS_BLING.keys(), who, Connector.BLING_MCP, f"conta-{company}", SECRETS[company]
        )

    def generation(self, company=A) -> int:
        return self.value("SELECT generation FROM bling_connections WHERE company_id = %s", company)

    async def rule(self, company=A, **changes) -> uuid.UUID:
        who, content = identity(OWNERS[company], company), replace(CONTENT, **changes)
        rule = await rules.save_draft(self.database, who, self.generation(company), None, 0, content)
        await rules.publish(self.database, who, rule, 1, (await rules.read_draft(self.database, who, rule, 1)).id)
        return rule

    async def turn(self, mode: Mode, company=A) -> None:
        await set_mode(self.database, identity(OWNERS[company], company), mode, live_allowed=True)

    def hire(self, number: int, unit: uuid.UUID, company=A) -> uuid.UUID:
        """Uma pessoa fictícia a mais, com a senha das outras."""
        person = uuid.uuid4()
        self.query(
            "INSERT INTO users (id, email, name, email_verified_at) VALUES (%s, %s, %s, now())",
            person,
            f"vendedor{number}-{person.hex[:6]}@demo.example",
            f"Vendedor Fictício {number}",
        )
        self.query(
            "INSERT INTO user_credentials (user_id, password_hash) "
            "SELECT %s, password_hash FROM user_credentials WHERE user_id = %s",
            person,
            OWNERS[company],
        )
        self.query(
            "INSERT INTO company_memberships (company_id, user_id, role) VALUES (%s, %s, 'seller')", company, person
        )
        self.query(
            "INSERT INTO unit_memberships (company_id, user_id, unit_id) VALUES (%s, %s, %s)", company, person, unit
        )
        return person

    async def seat(self, person, unit, code: int, store: int, company=A) -> Seller:
        """O vínculo do vendedor, e o computador dele, autorizado e com ele dentro."""
        owner = OWNERS[company]
        await self.person(person, str(code), actor=owner, company=company, generation=self.generation(company))
        session, _, computer = await self.computer(person, unit, company, owner)
        return Seller(person, unit, code, store, session, computer)

    async def tell(self, number: int, name: str, company=A, kind="order.updated", ago: float = 0) -> int:
        """Só o código do pedido: a situação, o vendedor e o valor vêm da leitura."""
        content = message(number, name, kind, ago=ago, loja=None, vendedor=None, situacao=None, total=None)
        content["companyId"] = f"conta-{company}"
        answer = await self.http.post(f"/eventos/bling/{self.sources[company]}", **signed(content, SECRETS[company]))
        return answer.status_code

    def offered(self, company=A) -> list[tuple]:
        return self.query(
            "SELECT s.order_ref, o.user_id, o.unit_id, o.computer_id, v.offer_product FROM offers o "
            "JOIN pos_orders s ON s.id = o.sale_id JOIN offer_rule_versions v ON v.id = o.version_id "
            "WHERE o.company_id = %s ORDER BY o.id",
            company,
        )

    def stocked(self, deposit: str, amount: Decimal | None = Decimal(9), product: str = Y) -> None:
        self.products.put(product, deposit, None if amount is None else str(amount))
