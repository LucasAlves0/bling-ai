"""Vendas fictícias de ponta a ponta no banco: a entrada dos avisos, um Bling de mentira e o worker."""

import asyncio
import json
import uuid
from collections import defaultdict
from dataclasses import replace
from decimal import Decimal

import httpx
from access_support import identity
from pos_support import ACCOUNT, SECRET, message, signed
from session_support import ANA, SETTINGS, A
from support import eventually
from test_bling_storage import KEY, settings
from test_links import LinkTestCase
from test_session_routes import Browser

from app.application import create_app
from app.config import PosSettings, WorkerDatabase
from app.integrations.codes import Connector
from app.jobs.queue import create_queue
from app.jobs.worker import Worker, WorkerOptions
from app.pos.intake import register_source
from app.pos.projection import ListedSale, Listing, Place, Projection
from app.pos.worker import register_pos_tasks
from app.sales_orders import SaleItem, SaleSnapshot
from app.tool_response import ResourceNotFound

OPEN, DONE, CANCELLED, STRANGE = "6", "9", "12", "99"
STATUSES = [{"id": 6, "nome": "Em aberto"}, {"id": 9, "nome": "Atendido"}, {"id": 12, "nome": "Cancelado"}]
RULES = {
    "incluidas": [{"nome": "Atendido"}],
    "abertas": [{"nome": "Em aberto"}],
    "canceladas": [{"nome": "Cancelado"}],
}
PUMP = SaleItem("31", "BOMBA-1", "Bomba de drenagem", Decimal(1), Decimal("150.5"))
SEAL = SaleItem("32", "RET-1", "Retentor", Decimal(1), Decimal("20"))


def sale(order: int | str = 501, **changes) -> SaleSnapshot:
    return replace(SaleSnapshot(str(order), "9001", "101", "7", OPEN, Decimal("150.5"), (PUMP,)), **changes)


class FakeSales:
    """O que o Bling responderia. `gates` prende uma leitura, para outra passar na frente sem depender do relógio."""

    def __init__(self) -> None:
        self.answers: dict[tuple[uuid.UUID, str], SaleSnapshot | Exception] = {}
        self.days: dict[uuid.UUID, list[ListedSale] | Exception] = defaultdict(list)
        self.reads: list[tuple[Place, str]] = []
        self.listings: list[Place] = []
        self.pages: list[int] = []
        self.paged: int | None = None  # quantas vendas em cada página; None: todas na primeira
        self.gates: dict[int, asyncio.Event] = {}  # pela ordem da leitura, a partir de 1

    def put(self, *sales: SaleSnapshot | Exception, company=A, order: str | None = None) -> None:
        for one in sales:
            self.answers[company, order or one.order] = one

    async def read(self, place: Place, order: str) -> SaleSnapshot:
        self.reads.append((place, order))
        answer, gate = self.answers.get((place.company, order), ResourceNotFound()), self.gates.get(len(self.reads))
        if gate is not None:
            await gate.wait()
        if isinstance(answer, BaseException):
            raise answer
        return answer

    async def reached(self, count: int = 1) -> None:
        """Espera a leitura de número `count` começar."""
        async with asyncio.timeout(30):
            while len(self.reads) < count:  # noqa: ASYNC110 (o contador já existe, e o limite acima evita travar)
                await asyncio.sleep(0.01)

    async def statuses(self, place: Place) -> list[dict]:
        return STATUSES

    async def listed(self, place: Place, start, end, page: int) -> Listing:
        self.listings.append(place)
        found = self.days[place.company]
        if isinstance(found, Exception):
            raise found
        self.pages.append(page)
        if self.paged is None:
            return Listing(found, None)
        part = found[(page - 1) * self.paged : page * self.paged]
        return Listing(part, page + 1 if page * self.paged < len(found) else None)


class IntakeTestCase(LinkTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.keys = settings(KEY).keys()
        self.app = create_app(SETTINGS, settings(KEY), pos=PosSettings(_env_file=None, events=True))
        self.app.state.database = self.database
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url=SETTINGS.public_url)
        self.addAsyncCleanup(self.http.aclose)
        self.mine = await self.source()
        self.bling = FakeSales()
        self.bling.put(sale(501))
        self.projection = self.new_projection()

    def new_projection(self) -> Projection:
        """Como em outro worker: o próprio pool, e o mesmo Bling."""
        return Projection(self.open(WorkerDatabase), self.bling)

    async def source(self, actor=ANA, company=A, account=ACCOUNT, secret=SECRET) -> uuid.UUID:
        who = identity(actor, company)
        return await register_source(self.database, self.keys, who, Connector.BLING_MCP, account, secret)

    async def send(self, content=None, source=None, secret=SECRET) -> int:
        answer = await self.http.post(f"/eventos/bling/{source or self.mine}", **signed(content or message(), secret))
        return answer.status_code

    async def tab(self, person=ANA, company=A) -> Browser:
        """Uma aba de alguém que já entrou."""
        return Browser(self.http, await self.enter(person, company))

    async def follow(self, name="ev-1", order=501, kind="order.updated", source=None, secret=SECRET, **changes) -> None:
        """Um aviso chega e é respondido."""
        content = message(order, name, kind, **changes)
        content |= {"companyId": changes.pop("account", None) or content["companyId"]}
        self.assertEqual(await self.send(content, source, secret), 204)
        await self.projection.follow(self.event(name))

    def publish_rules(self, company=A, actor=ANA, rules=None) -> None:
        self.query("UPDATE business_rules SET ended_at = now() WHERE company_id = %s AND ended_at IS NULL", company)
        self.query(
            "INSERT INTO business_rules (company_id, number, content, edited_by, updated_at, published_by, "
            "published_at) SELECT %s, coalesce(max(number), 0) + 1, %s, %s, now(), %s, now() FROM business_rules "
            "WHERE company_id = %s",
            company,
            json.dumps(rules or RULES),
            actor,
            actor,
            company,
        )

    def event(self, name: str) -> uuid.UUID:
        """O mais novo com este nome: outra conexão pode ter usado o mesmo."""
        return self.value("SELECT id FROM bling_events WHERE event_id = %s ORDER BY id DESC", name)

    def events(self, company=A) -> list[tuple]:
        return self.query(
            "SELECT event_id, state, outcome, attempts FROM bling_events WHERE company_id = %s ORDER BY id", company
        )

    def jobs(self, *states) -> int:
        counted = "SELECT count(*) FROM fila.procrastinate_jobs WHERE status::text = ANY(%s)"
        return self.value(counted, list(states or ("todo",)))

    async def work(self, *projections: Projection, **options) -> None:
        """Um worker de verdade para cada projeção, até a fila esvaziar."""
        limits = WorkerOptions(poll_seconds=0.1, reconnect_seconds=0.2)
        workers = []
        for projection in projections or (self.projection,):
            queue = create_queue(self.settings(WorkerDatabase), register_pos_tasks(projection))
            workers.append(Worker(self.open(WorkerDatabase), queue, limits, **options))
        running = [asyncio.create_task(worker.run()) for worker in workers]
        try:
            await eventually(lambda: self.jobs("todo", "doing") == 0)
        finally:
            for worker in workers:
                worker.stop()
            await asyncio.wait_for(asyncio.gather(*running), 30)
