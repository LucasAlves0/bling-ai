"""O que o worker faz com os avisos: a tarefa de cada um, as conferências periódicas e a limpeza."""

import logging
import uuid
from collections.abc import Callable

from procrastinate import App
from sqlalchemy import text

from app.access.context import service_transaction
from app.bling_mcp import BlingConnections
from app.config import AccessSettings, BlingSettings
from app.database.engine import Database
from app.integrations.storage import DatabaseConnections
from app.jobs.queue import Backoff, Result, idempotent_task
from app.jobs.worker import Chore
from app.offers.evaluation import BlingStock, OfferEvaluator
from app.offers.push import OfferPusher
from app.pos.intake import EVENT_TASK
from app.pos.projection import BlingSales, Projection
from app.products.source import ProductSource

logger = logging.getLogger("app.jobs")

TIMEOUT_SECONDS = 90
RETRY = Backoff(max_attempts=5, first_delay=2)
CHECK_EVERY_SECONDS = 15
OFFERS_EVERY_SECONDS = 10
PUSH_EVERY_SECONDS = 10
LOOK_EVERY_SECONDS = 60  # cada empresa, só de LISTING_SECONDS em LISTING_SECONDS


def service_connections(database: Database, access: AccessSettings, bling: BlingSettings) -> BlingConnections:
    """As mesmas conexões da API, abertas pelo serviço. O worker consulta e renova; nunca autoriza nem desliga."""
    store = DatabaseConnections(lambda: database, access, bling.keys(), enter=service_transaction)
    return BlingConnections(bling, store)


def offer_evaluator(
    database: Database,
    access: AccessSettings,
    connections: BlingConnections,
    products: ProductSource | None = None,
    *,
    live: bool = False,
    learned: bool = False,
    pusher: OfferPusher | None = None,
) -> OfferEvaluator:
    stock = BlingStock(connections, products) if products else None
    return OfferEvaluator(database, access, stock, live=live, learned=learned, pusher=pusher)


def pos_projection(database: Database, connections: BlingConnections, offers: OfferEvaluator) -> Projection:
    return Projection(database, BlingSales(connections), offers.judge)


def register_pos_tasks(projection: Projection) -> Callable[[App], None]:
    def register(queue: App) -> None:
        @idempotent_task(queue, EVENT_TASK, timeout=TIMEOUT_SECONDS, retry=RETRY)
        async def process(*, attempt: int, evento: str) -> Result:
            # A venda é gravada por `follow`, com o próprio controle de repetição: executar de novo não muda nada.
            await projection.follow(uuid.UUID(evento))
            return {}

    return register


def pos_chores(projection: Projection, offers: OfferEvaluator, pusher: OfferPusher) -> tuple[Chore, ...]:
    return (
        Chore("avisar navegadores", PUSH_EVERY_SECONDS, pusher.deliver),
        Chore("avaliar sugestões", OFFERS_EVERY_SECONDS, offers.catch_up),
        Chore("conferir vendas", CHECK_EVERY_SECONDS, projection.check_due),
        Chore("procurar vendas", LOOK_EVERY_SECONDS, projection.find_missing),
        Chore("limpeza", 3600, housekeeping),
    )


async def housekeeping(database: Database) -> None:
    """Apaga o que já cumpriu o papel: avisos e tarefas depois de 30 dias, e vendas depois de 90."""
    async with database.transaction() as session:
        found = (await session.execute(text("SELECT * FROM housekeeping()"))).one()
        sales = await session.scalar(text("SELECT forget_pos_orders()"))
    if any((*found, sales)):
        logger.info(
            "Limpeza: %d avisos, %d tarefas, %d resultados e %d vendas antigos.",
            found.events,
            found.jobs,
            found.results,
            sales,
        )
