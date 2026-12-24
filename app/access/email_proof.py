"""Provar que o e-mail da conta é da pessoa. Desenho em docs/AUTHENTICATION.md.

Só para quem já tinha conta: quem aceita um convite pelo link do e-mail já provou. A senha certa abre uma
sessão que só consegue pedir o link, usá-lo e sair.
"""

import logging
import uuid

from sqlalchemy import text

from app.access.accounts import TooManyAttempts
from app.access.sessions import OpenedSession, SessionIncomplete, Step, limits
from app.access.tokens import hash_token, is_token, new_token
from app.config import AccessSettings
from app.database.engine import Database
from app.jobs.mail import queue_mail

logger = logging.getLogger("app.access")


class ProofLimit(Exception):
    def __init__(self) -> None:
        super().__init__("Já foram enviados muitos links hoje. Espere até amanhã ou use o último que recebeu.")


class ProofRefused(Exception):
    """O link não serve. `expired` diz se ele já foi bom, o que só a própria pessoa fica sabendo."""

    def __init__(self, expired: bool) -> None:
        self.expired = expired
        super().__init__(
            "Este link já foi usado ou venceu. Peça outro."
            if expired
            else "Este link não confirma o e-mail desta conta. Confira se você entrou com a conta certa."
        )


async def request_proof(database: Database, settings: AccessSettings, token: str) -> None:
    """Pede o envio do link ao endereço da conta desta sessão. O anterior deixa de valer."""
    if not is_token(token):
        raise SessionIncomplete(Step.NONE)
    async with database.transaction() as session:
        statement = text("SELECT * FROM request_email_proof(:token, :hours, :idle, :seller_idle)")
        values = {"token": hash_token(token), "hours": settings.email_link_hours, **limits(settings)}
        found = (await session.execute(statement, values)).one()
        if found.message is not None:
            await queue_mail(session, found.message)
    if found.outcome is None:
        raise SessionIncomplete(Step(found.step))
    if found.outcome == "wait":
        raise TooManyAttempts(found.wait_seconds)
    if found.outcome == "limit":
        raise ProofLimit()


async def prove(database: Database, settings: AccessSettings, token: str, code: str) -> OpenedSession:
    """Usa o link na sessão da própria pessoa. O código da sessão muda, porque ela passa a poder mais."""
    if not is_token(token):
        raise SessionIncomplete(Step.NONE)
    if not is_token(code):
        raise ProofRefused(expired=False)
    replacement, replacement_hash = new_token()
    correlation = uuid.uuid4()
    async with database.transaction() as session:
        statement = text("SELECT * FROM prove_email(:token, :new, :code, :idle, :seller_idle, :correlation)")
        values = {
            "token": hash_token(token),
            "new": replacement_hash,
            "code": hash_token(code),
            "correlation": correlation,
            **limits(settings),
        }
        found = (await session.execute(statement, values)).one()
    if found.outcome is None:
        raise SessionIncomplete(Step(found.step))
    if found.outcome != "verified":
        logger.warning("Link de confirmação recusado: %s correlacao=%s", found.outcome, correlation)
        raise ProofRefused(expired=found.outcome == "expired")
    return OpenedSession(Step(found.step), replacement)


async def delivery(database: Database, user_id: uuid.UUID) -> str | None:
    """Como está o último link pedido, ou None se nenhum foi."""
    async with database.transaction() as session:
        return await session.scalar(text("SELECT proof_delivery(:user)"), {"user": user_id})
