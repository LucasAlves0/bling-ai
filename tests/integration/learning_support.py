"""Uma loja fictícia com um hábito fácil de contar à mão: quem leva X leva Y em metade das vezes."""

import uuid
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from app_support import app
from session_support import ANA, A
from store_support import OTHER, SETTINGS_BLING, StoreTestCase, X, Y
from test_session_routes import Browser

from app.config import PosSettings, WorkerDatabase
from app.learning.curation import window
from app.learning.history import Coverage, PastLine, PastOrder
from app.learning.learner import Learner
from app.learning.pairs import Criteria
from app.learning.simulated import SimulatedHistory
from app.pos.worker import offer_evaluator, pos_projection, service_connections
from app.products.source import Product

LEARNING = "/aprendizado"
START, END = window(Criteria())
ACCEPT = {
    "vista": 0,
    "aceito": True,
    "titulo": "Bomba com retentor",
    "compatibilidade": "confirmed",
    "evidencia": "Conferido pela equipe fictícia no catálogo de teste.",
}


def sold(number: str, day: int, *products: str, store: str = "101", status: int = 9) -> PastOrder:
    lines = tuple(
        PastLine(str(place), product, f"COD-{product}", f"Peça fictícia {product}", Decimal(1))
        for place, product in enumerate(products, 1)
    )
    return PastOrder(number, START + timedelta(days=day), status, store, lines)


def habit(store: str = "101") -> tuple[PastOrder, ...]:
    """Dois pedidos por dia. Em cada três dias: X com Y, X sozinho e outra peça; o segundo é sempre de outra peça.

    Nos 135 dias da descoberta: 270 cestas, 90 com X, 45 com Y e 45 com os dois. Nos 45 seguintes: 90, 30, 15 e 15.
    """
    first = {0: (X, Y), 1: (X,), 2: (OTHER,)}
    days = (END - START).days + 1
    return tuple(
        one
        for day in range(days)
        for one in (sold(f"a{day}", day, *first[day % 3], store=store), sold(f"b{day}", day, OTHER, store=store))
    )


class LearningTestCase(StoreTestCase):
    """Conexão, worker, banco e rotas de verdade. Bling, catálogo e vendas passadas são inventados."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.products.products += [Product(code, f"COD-{code}", f"Peça {code}", None, True) for code in (X, Y, OTHER)]
        self.history = SimulatedHistory(habit(), Coverage(START, END, True))
        for changed in (
            patch.object(app.state, "history_source", self.history),
            patch.object(app.state, "pos", self.settings_of(learned=True)),
            # A loja inventada tem dias fixos: sem isto, uma execução que cruza a meia-noite perderia a cobertura.
            patch("app.learning.curation.window", lambda _: (START, END)),
        ):
            changed.start()
            self.addCleanup(changed.stop)
        self.learner = self.new_learner()

    @staticmethod
    def settings_of(*, learned: bool) -> PosSettings:
        return PosSettings(_env_file=None, events=True, offers=True, learned=learned)

    def new_learner(self, source=...) -> Learner:
        database = self.open(WorkerDatabase)
        connections = service_connections(database, app.state.access, SETTINGS_BLING)
        connections.transport = self.fake.transport()
        self.addAsyncCleanup(connections.close)
        return Learner(database, connections, self.history if source is ... else source)

    def selling(self, *, learned: bool):
        """O worker que avalia as vendas, com a chave deste servidor."""
        database = self.open(WorkerDatabase)
        connections = service_connections(database, app.state.access, SETTINGS_BLING)
        connections.transport = self.fake.transport()
        self.addAsyncCleanup(connections.close)
        offers = offer_evaluator(database, app.state.access, connections, self.products, live=True, learned=learned)
        return pos_projection(database, connections, offers)

    async def ok(self, answer) -> None:
        self.assertEqual((answer.status_code, answer.json()), (200, {"resultado": "feito"}))

    async def status(self, tab: Browser) -> dict:
        answer = await tab.get(LEARNING)
        self.assertEqual(answer.status_code, 200, answer.text)
        return answer.json()

    async def learned(self, tab: Browser, unit: uuid.UUID | None = None) -> dict:
        """Pede, faz e abre uma análise."""
        await self.ok(await tab.post(f"{LEARNING}/analises", unidade=unit and str(unit)))
        self.assertEqual(await self.learner.work(), "feita")
        return await self.newest(tab)

    async def newest(self, tab: Browser) -> dict:
        run = (await self.status(tab))["analises"][0]["id"]
        return (await tab.get(f"{LEARNING}/analises/{run}")).json()

    async def decide(self, tab: Browser, pair: dict, **changes):
        return await tab.post(f"{LEARNING}/pares/{pair['id']}/decisao", **(ACCEPT | changes))

    async def publish(self, tab: Browser, seen: str | None = None, details: dict | None = None):
        details = details or await self.newest(tab)
        ready = [
            one["decisao"]["id"]
            for one in details["pares"]
            if one["decisao"] and one["decisao"]["aceito"] and one["decisao"]["compatibilidade"] == "confirmed"
        ]
        return await tab.post(
            f"{LEARNING}/publicacao",
            analise=details["analise"]["id"],
            vista=seen,
            decisoes=ready or [str(uuid.uuid4())],
        )

    async def in_force(self, tab: Browser) -> dict:
        """Uma análise com o par X → Y aceito e publicado."""
        found = await self.learned(tab)
        await self.ok(await self.decide(tab, pair_of(found)))
        await self.ok(await self.publish(tab))
        return (await self.status(tab))["em_vigor"]

    def valid(self, company=A) -> list[tuple]:
        """As regras de sugestão que valem agora."""
        return self.query(
            "SELECT trigger_product, offer_product, title FROM offer_rule_versions "
            "WHERE company_id = %s AND published_at IS NOT NULL AND ended_at IS NULL ORDER BY id",
            company,
        )

    def trail(self, last: int) -> list[tuple]:
        found = self.query(
            "SELECT action, outcome, actor_id = %s FROM audit_events WHERE company_id = %s ORDER BY id DESC LIMIT %s",
            ANA, A, last,
        )  # fmt: skip
        return found[::-1]


def pair_of(details: dict, trigger: str = X) -> dict:
    return next(one for one in details["pares"] if one["produto_x"]["id"] == trigger)
