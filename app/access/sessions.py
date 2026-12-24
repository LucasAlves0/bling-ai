"""Sessões: abrir, conferir, escolher a empresa e encerrar. Desenho em docs/SESSIONS.md.

Nada fica na memória deste processo: cada requisição pergunta ao banco, então um encerramento vale na
seguinte, em qualquer processo da API. Datas e prazos são os do relógio do banco.

Nenhuma rota usa este módulo antes da entrega 4.2.2.
"""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from sqlalchemy import text

from app.access.accounts import SignInRefused, confirm_password
from app.access.context import Identity
from app.access.tokens import hash_token, is_token, new_token
from app.config import AccessSettings
from app.database.engine import Database

logger = logging.getLogger("app.access")

# Trocar a senha ou o segundo fator pede uma senha digitada há pouco.
RECENT_PASSWORD = timedelta(minutes=10)


class Step(StrEnum):
    """O que falta, calculado pelo banco. Só READY permite alcançar dados de uma empresa."""

    NONE = "none"  # nenhuma sessão com este código
    ENDED = "ended"  # encerrada pela pessoa ou por uma mudança no acesso
    EXPIRED = "expired"  # prazo total ou inatividade
    # As três seguintes ainda não existem no banco: chegam nas entregas 4.2.3 e 4.2.4.
    EMAIL = "email"
    SECOND_FACTOR = "second_factor"
    ENROLLMENT = "enrollment"
    COMPANY = "company"  # falta escolher a empresa
    READY = "ready"

    @classmethod
    def _missing_(cls, _: object) -> "Step":
        # Um banco mais novo que este código: na dúvida, não há sessão.
        return cls.NONE

    @property
    def alive(self) -> bool:
        return self not in (Step.NONE, Step.ENDED, Step.EXPIRED)


class SignOut(StrEnum):
    """O que havia quando a pessoa pediu para sair."""

    CLOSED = "closed"  # estava aberta, e foi encerrada agora
    EXPIRED = "expired"  # já tinha vencido
    ENDED = "ended"  # já tinha sido encerrada, por ela ou por uma mudança no acesso
    NONE = "none"  # nenhuma sessão com este código


class SessionIncomplete(Exception):
    """A sessão não pode ser usada. A etapa diz o que falta."""

    def __init__(self, step: Step) -> None:
        self.step = step
        super().__init__("A entrada ainda não foi concluída." if step.alive else "Entre novamente para continuar.")


class ReauthenticationRequired(Exception):
    """O vínculo com a empresa pedida é mais novo que a senha desta sessão, que continua como estava."""

    def __init__(self) -> None:
        super().__init__("Seu acesso a esta empresa mudou. Entre novamente para usá-la.")


class CodeReplaced(Exception):
    """A saída geral chegou com um código que outra aba já trocou. Nada foi encerrado."""

    def __init__(self) -> None:
        super().__init__("A sessão mudou em outra aba, e nada foi encerrado. Tente de novo.")


@dataclass(frozen=True)
class CurrentSession:
    """O retrato de uma sessão no instante da leitura. Vale para uma requisição; não o guarde."""

    step: Step
    session_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None
    company_id: uuid.UUID | None = None
    expires_at: datetime | None = None
    since_password: timedelta | None = None

    def identity(self) -> Identity:
        """O único caminho entre uma sessão e os dados de uma empresa."""
        if self.step is not Step.READY or self.user_id is None or self.company_id is None:
            raise SessionIncomplete(self.step)
        return Identity(self.user_id, self.company_id)

    @property
    def password_is_recent(self) -> bool:
        return self.step.alive and self.since_password is not None and self.since_password <= RECENT_PASSWORD


@dataclass(frozen=True)
class OpenedSession:
    step: Step
    # Fora do repr, como o código de um convite. Só deve ir para o cookie.
    token: str = field(repr=False)


async def open_session(database: Database, settings: AccessSettings, email: str, password: str) -> OpenedSession:
    """Confere a senha e abre uma sessão, na mesma transação que confirma a senha."""
    confirmed = await confirm_password(database, email, password)
    token, token_hash = new_token()
    correlation = uuid.uuid4()
    async with database.transaction() as session:
        step = await session.scalar(
            text(
                "SELECT open_session(:email, :verified, :renewed, :started, :token, :hours, :idle, :seller_idle, "
                ":correlation)"
            ),
            {
                "email": confirmed.email,
                "verified": confirmed.verified,
                "renewed": confirmed.renewed,
                "started": confirmed.started_at,
                "token": token_hash,
                "hours": settings.session_hours,
                "correlation": correlation,
                **_limits(settings),
            },
        )
    if step is None:  # a senha ou a conta mudou durante o cálculo
        raise SignInRefused()
    logger.info("Sessão aberta: etapa=%s correlacao=%s", Step(step), correlation)
    return OpenedSession(Step(step), token)


def _limits(settings: AccessSettings) -> dict[str, int]:
    return {"idle": settings.idle_minutes, "seller_idle": settings.seller_idle_minutes}


async def read_session(
    database: Database, settings: AccessSettings, token: str, *, activity: bool = True
) -> CurrentSession:
    """`activity` diz se esta requisição é da pessoa. Uma consulta automática da página não é."""
    if not is_token(token):
        return CurrentSession(Step.NONE)
    async with database.transaction() as session:
        statement = text("SELECT * FROM read_session(:token, :activity, :idle, :seller_idle)")
        values = {"token": hash_token(token), "activity": activity, **_limits(settings)}
        found = (await session.execute(statement, values)).one()
    step = Step(found.step)
    if not step.alive:
        return CurrentSession(step)
    since = timedelta(seconds=found.confirmed_seconds)
    return CurrentSession(step, found.session_id, found.user_id, found.company_id, found.expires_at, since)


async def choose_company(
    database: Database, settings: AccessSettings, token: str, company_id: uuid.UUID
) -> OpenedSession | None:
    """Um código novo para a mesma sessão, ou None se a pessoa não puder usar essa empresa.

    O código anterior deixa de valer na mesma transação. O prazo total continua o mesmo. Se o vínculo for
    mais novo que a senha, nada muda e `ReauthenticationRequired` pede um novo login.
    """
    if not is_token(token):
        raise SessionIncomplete(Step.NONE)
    replacement, replacement_hash = new_token()
    correlation = uuid.uuid4()
    async with database.transaction() as session:
        result = await session.scalar(
            text("SELECT choose_company(:token, :replacement, :company, :idle, :seller_idle, :correlation)"),
            {
                "token": hash_token(token),
                "replacement": replacement_hash,
                "company": company_id,
                "correlation": correlation,
                **_limits(settings),
            },
        )
    if result == "refused":
        logger.warning("Empresa recusada para a sessão: correlacao=%s", correlation)
        return None
    if result == "reauthenticate":
        logger.warning("Empresa pede nova autenticação: correlacao=%s", correlation)
        raise ReauthenticationRequired()
    step = Step(result)
    if not step.alive:
        raise SessionIncomplete(step)
    return OpenedSession(step, replacement)


async def close_session(database: Database, settings: AccessSettings, token: str) -> SignOut:
    """Encerra a sessão deste código, mesmo que outra aba o tenha trocado há menos de dois minutos.

    Quem chama apaga o cookie em qualquer resposta.
    """
    if not is_token(token):
        return SignOut.NONE
    async with database.transaction() as session:
        statement = text("SELECT close_session(:token, :idle, :seller_idle, :correlation)")
        values = {"token": hash_token(token), "correlation": uuid.uuid4(), **_limits(settings)}
        return SignOut(await session.scalar(statement, values))


async def close_all_sessions(database: Database, settings: AccessSettings, token: str) -> int:
    """Encerra todas as sessões da pessoa, em qualquer empresa, inclusive esta. Devolve quantas valiam.

    Só o código atual serve. Sem ele, nada é encerrado e a recusa é explícita: zero pareceria um sucesso.
    """
    if not is_token(token):
        raise SessionIncomplete(Step.NONE)
    async with database.transaction() as session:
        statement = text("SELECT * FROM close_all_sessions(:token, :idle, :seller_idle, :correlation)")
        values = {"token": hash_token(token), "correlation": uuid.uuid4(), **_limits(settings)}
        found = (await session.execute(statement, values)).one()
    if found.step == "replaced":
        raise CodeReplaced()
    step = Step(found.step)
    if not step.alive:
        raise SessionIncomplete(step)
    return found.total
