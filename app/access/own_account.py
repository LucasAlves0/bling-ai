"""O que a própria pessoa muda na conta dela: as sessões abertas e o e-mail. Desenho em docs/ACCOUNT_SECURITY.md."""

import logging
import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Row, text

from app.access.accounts import TooManyAttempts, normalize_email
from app.access.email_proof import ProofLimit, ProofRefused
from app.access.factors import ProofNeeded
from app.access.sessions import OpenedSession, SessionIncomplete, Step, limits
from app.access.tokens import hash_token, is_token, new_token
from app.config import AccessSettings
from app.database.engine import Database
from app.jobs.mail import queue_mail

logger = logging.getLogger("app.access")


class SameEmail(Exception):
    def __init__(self) -> None:
        super().__init__("Este já é o e-mail da sua conta.")


class EmailTaken(Exception):
    """Só quem abriu o link recebido no endereço fica sabendo: ele é dessa pessoa."""

    def __init__(self) -> None:
        super().__init__("Este endereço já é usado por outra conta. O seu e-mail continua o mesmo.")


def _values(settings: AccessSettings, token: str, **more: Any) -> dict[str, Any]:
    if not is_token(token):
        raise SessionIncomplete(Step.NONE)
    return {"token": hash_token(token), **limits(settings), **more}


async def list_sessions(database: Database, settings: AccessSettings, token: str) -> Sequence[Row]:
    """Só as desta pessoa. O identificador não serve para entrar: o código só existe no cookie de cada aparelho."""
    async with database.transaction() as session:
        statement = text("SELECT * FROM own_sessions(:token, :idle, :seller_idle)")
        return (await session.execute(statement, _values(settings, token))).all()


async def end_session(database: Database, settings: AccessSettings, token: str, target: uuid.UUID) -> bool:
    """Falso se ela já tinha terminado, ou não é desta pessoa."""
    values = _values(settings, token, target=target, correlation=uuid.uuid4())
    async with database.transaction() as session:
        statement = text("SELECT * FROM close_own_session(:token, :target, :idle, :seller_idle, :correlation)")
        found = (await session.execute(statement, values)).one()
    if found.outcome is None:
        raise SessionIncomplete(Step(found.step))
    return found.outcome == "closed"


async def request_change(database: Database, settings: AccessSettings, token: str, email: str) -> None:
    """Pede o link ao endereço novo. Nada diz se ele já é de outra conta: nesse caso, a mensagem não sai."""
    values = _values(
        settings, token, email=normalize_email(email), hours=settings.email_link_hours, correlation=uuid.uuid4()
    )
    async with database.transaction() as session:
        statement = text(
            "SELECT * FROM request_email_change(:token, :email, :hours, :idle, :seller_idle, :correlation)"
        )
        found = (await session.execute(statement, values)).one()
        if found.message is not None:
            await queue_mail(session, found.message)
    match found.outcome:
        case None:
            raise SessionIncomplete(Step(found.step))
        case "stale":
            raise ProofNeeded()
        case "same":
            raise SameEmail()
        case "wait":
            raise TooManyAttempts(found.wait_seconds)
        case "limit":
            raise ProofLimit()


async def confirm_change(database: Database, settings: AccessSettings, token: str, code: str) -> OpenedSession:
    """Usa o link na sessão da própria pessoa. Encerra as outras sessões e avisa o endereço anterior."""
    replacement, replacement_hash = new_token()
    correlation = uuid.uuid4()
    values = _values(settings, token, new=replacement_hash, code=hash_token(code), correlation=correlation)
    if not is_token(code):
        raise ProofRefused(expired=False)
    async with database.transaction() as session:
        statement = text("SELECT * FROM confirm_email_change(:token, :new, :code, :idle, :seller_idle, :correlation)")
        found = (await session.execute(statement, values)).one()
        if found.message is not None:
            await queue_mail(session, found.message)
    if found.outcome is None:
        raise SessionIncomplete(Step(found.step))
    if found.outcome == "taken":
        raise EmailTaken()
    if found.outcome != "changed":
        logger.warning("Link de troca de e-mail recusado: %s correlacao=%s", found.outcome, correlation)
        raise ProofRefused(expired=found.outcome == "expired")
    return OpenedSession(Step(found.step), replacement)


async def cancel_change(database: Database, settings: AccessSettings, token: str) -> bool:
    """False se não havia mais o que cancelar: a troca já tinha sido concluída, cancelada ou vencida."""
    async with database.transaction() as session:
        statement = text("SELECT * FROM cancel_email_change(:token, :idle, :seller_idle)")
        answer = (await session.execute(statement, _values(settings, token))).one()
    if (step := Step(answer.step)) not in (Step.COMPANY, Step.READY):
        raise SessionIncomplete(step)
    return answer.cancelled


async def pending_change(database: Database, user_id: uuid.UUID) -> tuple[str, datetime] | None:
    async with database.transaction() as session:
        row = (await session.execute(text("SELECT * FROM pending_email_change(:user)"), {"user": user_id})).one()
    return (row.email, row.expires_at) if row.email else None
