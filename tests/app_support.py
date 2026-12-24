"""A aplicação real, montada só com valores fictícios: nenhum teste lê o .env por este caminho."""

import unittest
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import httpx

from app.access.permissions import Role
from app.access.sessions import CurrentSession, Step
from app.application import create_app
from app.config import AccessSettings

PERSON, COMPANY = uuid.uuid4(), uuid.uuid4()
SETTINGS = AccessSettings(_env_file=None, bling_company=COMPANY)
BASE = SETTINGS.public_url
CALLBACK_BASE = "http://127.0.0.1:8000"  # só para a volta do Bling e as verificações

app = create_app(SETTINGS)


def session(
    step: Step = Step.READY, *, minutes: float = 0, role: Role = Role.OWNER, company: uuid.UUID | None = COMPANY
) -> CurrentSession:
    if not step.alive:
        return CurrentSession(step)
    if step is not Step.READY:
        role = company = None
    expires = datetime.now(UTC) + timedelta(hours=12)
    return CurrentSession(step, uuid.uuid4(), PERSON, company, role, expires, timedelta(minutes=minutes))


def client(**options) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE, **options)


def sign_in(case: unittest.TestCase, current: CurrentSession | None = None) -> AsyncMock:
    """Como se o banco tivesse respondido que há esta sessão. O guard e as regras continuam os reais.

    Com o PostgreSQL de verdade, o mesmo caminho está em tests/integration/test_session_routes.py.
    """
    reading = AsyncMock(return_value=current or session())
    for changed in (
        patch.object(app.state, "database", object()),
        patch("app.routers.guard.read_session", reading),
        patch("app.routers.bling_auth.still_owner", AsyncMock(return_value=True)),
    ):
        changed.start()
        case.addCleanup(changed.stop)
    return reading
