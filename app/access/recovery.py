"""Redefinir a senha pelo link e trocá-la já dentro. Desenho em docs/ACCOUNT_SECURITY.md.

O link prova que a pessoa lê o e-mail da conta. Com o segundo fator, isso não basta: ela também digita um
código. Nada aqui abre uma sessão, e nada devolve o link a quem o pediu.
"""

import logging
import uuid
from dataclasses import dataclass

from sqlalchemy import text

from app.access import passwords
from app.access.accounts import TooManyAttempts, normalize_email
from app.access.context import load_profile
from app.access.factor_codes import Presented, read_code
from app.access.factor_keys import FactorUnavailable
from app.access.factors import (
    SUSPENDED,
    CodeAlreadyUsed,
    FactorRefused,
    ProofNeeded,
    factor_state,
    find_counter,
    present,
)
from app.access.sessions import CurrentSession, OpenedSession, SessionIncomplete, Step, confirm_identity, limits
from app.access.tokens import hash_token, is_token, new_token
from app.config import AccessSettings
from app.database.engine import Database
from app.jobs.mail import queue_mail

logger = logging.getLogger("app.access")


_LINK_SUSPENDED = (
    "A recuperação por e-mail desta conta foi suspensa depois de muitos códigos errados. A senha atual continua "
    "valendo: entre com ela e com o aplicativo, e a recuperação volta a funcionar."
)
# O que já não aceita tentativas, com o que a pessoa pode fazer. O código não é conferido, nem conta como erro.
_SUSPENSIONS = {"factor_suspended": SUSPENDED, "reset_suspended": _LINK_SUSPENDED}


class ResetRefused(Exception):
    """O link não serve. `expired` diz se ele já foi bom."""

    def __init__(self, expired: bool) -> None:
        self.expired = expired
        super().__init__(
            "Este link já foi usado, foi trocado por outro ou venceu. Peça um novo."
            if expired
            else "Este link não é válido. Confira se ele foi copiado inteiro ou peça um novo."
        )


class FactorRequired(Exception):
    def __init__(self) -> None:
        super().__init__("Digite também um código do aplicativo autenticador ou um código de emergência.")


@dataclass(frozen=True)
class ResetView:
    email: str
    has_factor: bool


async def request_reset(database: Database, email: str) -> None:
    """Pede o link. Não diz se ele será enviado: quem chama responde o mesmo para qualquer endereço."""
    async with database.transaction() as session:
        statement = text("SELECT request_password_reset(:email)")
        message = await session.scalar(statement, {"email": normalize_email(email)})
        if message is not None:
            await queue_mail(session, message)


async def view_reset(database: Database, code: str) -> ResetView:
    """Para a página se preparar. Não gasta o link."""
    if not is_token(code):
        raise ResetRefused(expired=False)
    async with database.transaction() as session:
        statement = text("SELECT * FROM view_password_reset(:code)")
        found = (await session.execute(statement, {"code": hash_token(code)})).one()
    _require_pending(found.state)
    return ResetView(found.email, found.has_factor)


def _require_pending(state: str) -> None:
    if state in ("invalid", "expired"):
        raise ResetRefused(expired=state == "expired")


def _kind(presented: Presented | None) -> str | None:
    if presented is None:
        return None
    return "app" if presented.digits else "recovery"


async def reset_password(
    database: Database, settings: AccessSettings, code: str, password: str, typed: str = ""
) -> None:
    """Troca a senha e encerra todas as sessões da pessoa. PasswordRejected se a nova não servir."""
    if not is_token(code):
        raise ResetRefused(expired=False)
    presented = read_code(typed) if typed else None
    if typed and presented is None:
        raise FactorRefused("Digite os seis números do aplicativo ou um código de emergência completo.")
    view = await view_reset(database, code)  # antes de reservar: uma senha fraca não gasta uma tentativa
    passwords.check_policy(password, view.email)
    with passwords.slot():
        async with database.transaction() as session:
            statement = text("SELECT * FROM begin_password_reset(:code, :typed)")
            attempt = (await session.execute(statement, {"code": hash_token(code), "typed": _kind(presented)})).one()
        _require_pending(attempt.state)
        if attempt.state == "factor_required":
            raise FactorRequired()
        if attempt.state in _SUSPENSIONS:
            raise FactorRefused(_SUSPENSIONS[attempt.state])
        if attempt.wait_seconds:
            raise TooManyAttempts(attempt.wait_seconds)
        passwords.check_policy(password, attempt.email, attempt.name)
        counter = None
        if attempt.factor is not None and presented is not None and presented.digits:
            counter = find_counter(settings.keys(), attempt, presented)
        new_hash = await passwords.hash_password(password)
    correlation = uuid.uuid4()
    async with database.transaction() as session:
        statement = text(
            "SELECT * FROM finish_password_reset(:code, :hash, :factor, :counter, :recovery, :started, :idle, "
            ":seller_idle, :correlation)"
        )
        values = {
            "code": hash_token(code),
            "hash": new_hash,
            "factor": attempt.factor,
            "counter": counter,
            "recovery": presented.recovery if presented else None,
            "started": attempt.started_at,
            "correlation": correlation,
            **limits(settings),
        }
        found = (await session.execute(statement, values)).one()
        for message in found.messages:
            await queue_mail(session, message)
    _require_pending(found.outcome)
    if found.outcome == "factor_required":
        raise FactorRequired()
    if found.outcome == "factor_reused":
        raise CodeAlreadyUsed()
    if found.outcome in _SUSPENSIONS:
        raise FactorRefused(_SUSPENSIONS[found.outcome])
    if found.outcome != "changed":
        logger.warning("Redefinição de senha recusada: correlacao=%s limite=%s", correlation, found.limit_reached)
        raise FactorRefused("Código incorreto. Confira e tente de novo.", found.wait_seconds)
    logger.info("Senha redefinida: correlacao=%s", correlation)


async def change_password(
    database: Database, settings: AccessSettings, token: str, current: CurrentSession, old: str, new: str, typed: str
) -> tuple[OpenedSession, bool]:
    """Troca a senha de quem já entrou. Devolve a sessão nova e se a troca aconteceu.

    Pede sempre a senha atual e, de quem o tem, o segundo fator, mesmo digitados há pouco. Depois que a senha
    atual confere, a sessão anterior já terminou: o navegador precisa receber a nova, com ou sem a troca.
    """
    profile = await load_profile(database, current.user_id)
    passwords.check_policy(new, profile.email, profile.name)
    if passwords.normalize(new) == passwords.normalize(old):
        raise passwords.PasswordRejected("A senha nova precisa ser diferente da atual.")
    if not typed and (await factor_state(database, current.user_id)).enabled:
        raise FactorRequired()
    opened = await confirm_identity(database, settings, token, old, current.company_id)
    try:
        if opened.step is Step.SECOND_FACTOR:
            opened = await present(database, settings, opened.token, typed)
        if not opened.step.identified:
            return opened, False
        return await _store(database, settings, opened.token, new), True
    except (FactorRefused, FactorUnavailable, TooManyAttempts, SessionIncomplete, ProofNeeded, passwords.PasswordsBusy):
        return opened, False


async def _store(database: Database, settings: AccessSettings, token: str, password: str) -> OpenedSession:
    with passwords.slot():
        new_hash = await passwords.hash_password(password)
    replacement, replacement_hash = new_token()
    correlation = uuid.uuid4()
    async with database.transaction() as session:
        statement = text("SELECT * FROM change_password(:token, :new, :hash, :idle, :seller_idle, :correlation)")
        values = {
            "token": hash_token(token),
            "new": replacement_hash,
            "hash": new_hash,
            "correlation": correlation,
            **limits(settings),
        }
        found = (await session.execute(statement, values)).one()
        if found.message is not None:
            await queue_mail(session, found.message)
    if found.outcome is None:
        raise SessionIncomplete(Step(found.step))
    if found.outcome != "changed":
        raise ProofNeeded()
    logger.info("Senha trocada: correlacao=%s", correlation)
    return OpenedSession(Step(found.step), replacement)
