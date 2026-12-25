"""A aplicação real, montada só com valores fictícios: nenhum teste lê o .env por este caminho."""

import unittest
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import httpx
from connection_store import MemoryConnections

from app.access.context import Identity
from app.access.permissions import Access, Role
from app.access.sessions import CurrentSession, Step
from app.application import create_app
from app.bling_mcp import BlingConnections
from app.business_rules.policy import INITIAL
from app.business_rules.versions import RulesVersion
from app.config import AccessSettings, BlingSettings
from app.http_security import CONTEXT_HEADER
from app.routers import guard

PERSON, COMPANY = uuid.uuid4(), uuid.uuid4()
OWNER = Identity(PERSON, COMPANY)
SETTINGS = AccessSettings(_env_file=None)
BASE = SETTINGS.public_url
CALLBACK_BASE = "http://127.0.0.1:8000"  # só para a volta do Bling e as verificações

BLING = BlingSettings(_env_file=None)
app = create_app(SETTINGS, BLING)


def session(
    step: Step = Step.READY, *, minutes: float = 0, role: Role = Role.OWNER, company: uuid.UUID | None = COMPANY
) -> CurrentSession:
    if not step.alive:
        return CurrentSession(step)
    if step is not Step.READY:
        role = company = None
    expires = datetime.now(UTC) + timedelta(hours=12)
    return CurrentSession(step, uuid.uuid4(), PERSON, company, role, expires, timedelta(minutes=minutes))


async def access_of(_database, _settings, current: CurrentSession) -> Access | None:
    """O que `session_access` responderia para esta sessão, sem unidades nem permissões adicionais."""
    if current.user_id is None or current.company_id is None or current.role is None:
        return None
    return Access(current.user_id, current.company_id, current.role)


async def present_context(request: httpx.Request) -> None:
    """Como a página: diz em que sessão e empresa está. Aqui, a sessão é a que o teste simulou."""
    current = getattr(guard.read_session, "return_value", None)
    if isinstance(current, CurrentSession):
        request.headers.setdefault(CONTEXT_HEADER, current.context)


def client(**options) -> httpx.AsyncClient:
    hooks = {"request": [present_context]}
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE, event_hooks=hooks, **options)


def sign_in(case: unittest.TestCase, current: CurrentSession | None = None) -> AsyncMock:
    """Como se o banco tivesse respondido que há esta sessão. O guard e as regras continuam os reais.

    Com o PostgreSQL de verdade, o mesmo caminho está em tests/integration/test_session_routes.py.
    """
    reading = AsyncMock(return_value=current or session())
    case.access = AsyncMock(side_effect=access_of)  # para um teste mudar o perfil no meio de uma operação
    connections = app.state.bling
    if not isinstance(connections.store, MemoryConnections):  # sem banco, as conexões também são simuladas
        connections = BlingConnections(BLING, MemoryConnections())
    case.rules = AsyncMock(return_value=RulesVersion(INITIAL))  # sem banco, vale a regra inicial
    for changed in (
        patch("app.routers.guard.current_rules", case.rules),
        patch.object(app.state, "database", object()),
        patch.object(app.state, "bling", connections),
        patch("app.routers.guard.read_session", reading),
        patch("app.routers.guard.current_access", case.access),
    ):
        changed.start()
        case.addCleanup(changed.stop)
    return reading
