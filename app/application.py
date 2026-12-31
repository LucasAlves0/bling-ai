"""Monta a API. Separado de app/main.py para os testes montarem a deles sem ler o .env."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI

from app.access.permissions import AccessDenied
from app.assistant import streaming
from app.bling_mcp import BlingConnections
from app.business_rules.versions import RulesUnreadable
from app.config import AccessSettings, BlingSettings, KnowledgeSettings, PosSettings
from app.database.engine import database_lifespan, install_database
from app.erp.coverage import Data
from app.http_security import install_http_security
from app.integrations.storage import DatabaseConnections
from app.learning.history import HistorySource
from app.products.bling import BlingProducts
from app.products.source import ProductSource
from app.route_rules import RULES, RouteAccess, check_routes
from app.routers import (
    alerts,
    bling_auth,
    business_rules,
    chat,
    conversations,
    events,
    integrations,
    invitations,
    learning,
    links,
    memory,
    offer_rules,
    offers,
    operations,
    own_account,
    panel,
    passwords,
    products,
    sales_orders,
    sessions,
    team,
)
from app.routers import assistant as assistant_routes
from app.routers import (
    attachments as attachment_routes,
)
from app.routers import knowledge as knowledge_routes
from app.routers import library as library_routes
from app.routers.conversations import Assistant
from app.routers.failures import explain_failed_query
from app.routers.guard import (
    AccessRefused,
    SessionGuard,
    explain_denied,
    explain_refusal,
    explain_unreadable_rules,
    guard_every_route,
)
from app.sales_service import QueryFailed
from app.web import install_web_interface


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    async with database_lifespan(app):
        try:
            yield
        finally:  # antes de fechar o banco: uma renovação em andamento ainda precisa gravar o acesso novo
            await streaming.settled()
            await app.state.bling.close()


def create_app(
    settings: AccessSettings,
    bling: BlingSettings,
    product_source: ProductSource | None = None,
    pos: PosSettings | None = None,
    assistant: Assistant | None = None,
    *,
    attachments: bool = False,
    history_source: HistorySource | None = None,
    knowledge: KnowledgeSettings | None = None,
) -> FastAPI:
    pos = pos or PosSettings(_env_file=None)
    bling.check(settings)
    pos.check(settings)
    knowledge = knowledge or KnowledgeSettings(_env_file=None)
    knowledge.check(settings)
    production = settings.environment == "production"
    if production and product_source is not None and product_source.simulated:
        raise RuntimeError("Uma fonte simulada de produtos não pode ser usada em produção.")
    if production and history_source is not None and history_source.simulated:
        raise RuntimeError("Vendas passadas inventadas não podem ser usadas em produção.")
    if production and assistant is not None and assistant.simulated:
        raise RuntimeError("Um assistente simulado não pode ser usado em produção.")
    app = FastAPI(
        title="Teseu API",
        lifespan=_lifespan,
        dependencies=[Depends(guard_every_route)],
        # A documentação descreve toda a API para quem ainda não entrou: só fora de produção.
        **({"docs_url": None, "redoc_url": None, "openapi_url": None} if production else {}),
    )
    app.state.access = settings
    if product_source is None and {Data.CATALOG, Data.STOCK} <= bling.reads:
        product_source = BlingProducts()
    app.state.product_source = product_source
    app.state.history_source = history_source  # só diz se há uma: quem lê as vendas passadas é o worker
    app.state.assistant = assistant
    app.state.pos = pos
    app.state.knowledge = knowledge  # a API só lê o banco: quem lê a pasta das publicações é o worker
    app.state.embedder = knowledge.embedder()
    # Só com uma análise de arquivos ligada no worker: sem ela, tudo ficaria em quarentena para sempre.
    app.state.attachments = attachments
    app.state.uploads = asyncio.Semaphore(attachment_routes.MAX_AT_ONCE)
    app.state.bling_keys = bling.keys()
    # O banco só existe depois de iniciar; por isso a função, e não o valor.
    connections = DatabaseConnections(lambda: app.state.database, settings, app.state.bling_keys)
    app.state.bling = BlingConnections(bling, connections)
    app.add_exception_handler(AccessRefused, explain_refusal)
    app.add_exception_handler(AccessDenied, explain_denied)
    app.add_exception_handler(QueryFailed, explain_failed_query)
    app.add_exception_handler(RulesUnreadable, explain_unreadable_rules)
    install_http_security(app, settings.public_url)
    install_database(app)
    for module in (
        sessions,
        own_account,
        passwords,
        team,
        links,
        bling_auth,
        integrations,
        business_rules,
        sales_orders,
        products,
        operations,
        panel,
        alerts,
        offer_rules,
        offers,
        learning,
        knowledge_routes,
        library_routes,
        chat,
        conversations,
        attachment_routes,
        memory,
        assistant_routes,
        invitations,
        events,
    ):
        app.include_router(module.router)
    install_web_interface(app)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "OK"}

    # Por último, com todas as rotas registradas: uma sem classificação impede o início.
    rules = {name: rule for name, rule in RULES.items() if not (production and rule.access is RouteAccess.DEVELOPMENT)}
    app.state.guard = SessionGuard(check_routes(app, rules), settings)
    return app
