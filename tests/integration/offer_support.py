"""Uma empresa fictícia pronta para sugerir: loja, vendedor, computador, depósito, regra e estoque de mentira."""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from access_support import identity
from sale_support import IntakeTestCase
from session_support import ANA, FABIO, SETTINGS, A
from test_links import DEPOSITO

from app.access.links import PlaceKind
from app.config import WorkerDatabase
from app.offers import rules
from app.offers.engine import Compatibility
from app.offers.evaluation import OfferEvaluator, StockAnswer
from app.offers.settings import Mode, set_mode
from app.pos.projection import Projection
from app.products.source import Product

BOMBA, RETENTOR = Product("31", "BOMBA-1", "Bomba fictícia"), Product("32", "RET-1", "Retentor fictício")
CONTENT = rules.Content(
    title="Bomba com retentor",
    trigger=BOMBA,
    offer=RETENTOR,
    unit=None,
    compatibility=Compatibility.CONFIRMED,
    evidence="Conferido no catálogo de teste",
    note=None,
    min_stock=Decimal(1),
    priority=50,
    starts_at=None,
    ends_at=None,
)


class FakeStock:
    def __init__(self) -> None:
        self.amounts: dict[str, Decimal | None] = {"32": Decimal(5)}
        self.asked: list[tuple] = []
        self.fail: Exception | None = None
        self.before: Callable[[], Awaitable[None]] | None = None  # o que muda enquanto o Bling responde

    async def available(self, place, products, deposits):
        self.asked.append((place, tuple(products), tuple(deposits)))
        if self.before is not None:
            await self.before()
        if self.fail is not None:
            raise self.fail
        return StockAnswer({product: self.amounts.get(product) for product in products}, datetime.now(UTC))


class OfferTestCase(IntakeTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.publish_rules()
        self.stock = FakeStock()
        self.evaluator = self.new_evaluator()
        self.projection = Projection(self.open(WorkerDatabase), self.bling, self.evaluator.judge)

    def new_evaluator(self, *, live: bool = False, stock=...) -> OfferEvaluator:
        return OfferEvaluator(self.open(WorkerDatabase), SETTINGS, self.stock if stock is ... else stock, live=live)

    async def prepare(self, mode: Mode = Mode.SHADOW) -> tuple[str, str, uuid.UUID]:
        """Tudo certo para uma sugestão. Cada teste estraga uma coisa."""
        await self.store()
        await self.person()
        self.deposit = await self.store(external="10", kind=PlaceKind.DEPOSIT)
        self.rule = await self.publish_rule()
        self.seat = await self.computer()
        await self.turn(mode)
        return self.seat

    async def turn(self, mode: Mode, actor=ANA, company=A) -> None:
        await set_mode(self.database, identity(actor, company), mode, live_allowed=True)

    async def publish_rule(self, actor=ANA, company=A, generation=1, **changes) -> uuid.UUID:
        who = identity(actor, company)
        rule = await rules.save_draft(self.database, who, generation, None, 0, replace(CONTENT, **changes))
        draft = await rules.read_draft(self.database, who, rule, 1)
        await rules.publish(self.database, who, rule, 1, draft.id)
        return rule

    def outcomes(self, company=A) -> list[str | None]:
        found = self.query("SELECT outcome FROM offer_decisions WHERE company_id = %s ORDER BY id", company)
        return [outcome for (outcome,) in found]

    def offers(self, company=A) -> list[tuple]:
        return self.query(
            "SELECT user_id, unit_id, computer_id, mode FROM offers WHERE company_id = %s ORDER BY id", company
        )

    def age_decisions(self, **interval) -> None:
        """Como se a tentativa anterior tivesse começado há mais tempo."""
        self.query("UPDATE offer_decisions SET claimed_at = %s", datetime.now(UTC) - timedelta(**interval))


SEATED = FABIO, DEPOSITO
