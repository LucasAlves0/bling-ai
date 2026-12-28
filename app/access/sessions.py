"""Sessões: abrir, conferir, escolher a empresa e encerrar. Desenho em docs/SESSIONS.md.

Nada fica na memória deste processo: cada requisição pergunta ao banco, então um encerramento vale na
seguinte, em qualquer processo da API. Datas e prazos são os do relógio do banco.
"""

import hashlib
import logging
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum

from sqlalchemy import text

from app.access import passwords
from app.access.accounts import ConfirmedPassword, Purpose, SignInRefused, check_attempt, confirm_password
from app.access.context import Identity, SessionMark
from app.access.permissions import Access, Permission, Role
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
    EMAIL = "email"  # falta provar que o e-mail da conta é da pessoa
    SECOND_FACTOR = "second_factor"  # falta o código do aplicativo autenticador
    ENROLLMENT = "enrollment"  # o perfil exige o segundo fator, e a pessoa ainda não o cadastrou
    COMPANY = "company"  # falta escolher a empresa
    READY = "ready"

    @classmethod
    def _missing_(cls, _: object) -> "Step":
        # Um banco mais novo que este código: na dúvida, não há sessão.
        return cls.NONE

    @property
    def alive(self) -> bool:
        return self not in (Step.NONE, Step.ENDED, Step.EXPIRED)

    @property
    def identified(self) -> bool:
        """A pessoa já provou quem é. Antes disso, nem as empresas dela aparecem."""
        return self in (Step.COMPANY, Step.READY)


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
    role: Role | None = None  # na empresa escolhida, lido agora
    expires_at: datetime | None = None
    since_password: timedelta | None = None
    epoch: int = 0  # muda a cada troca de empresa, e nunca volta

    @property
    def context(self) -> str:
        """O que a página apresenta para dizer em que sessão e em que empresa ela está. Não é segredo e não abre nada.

        Em resumo, e não às claras: a página só precisa saber se mudou, e não de qual sessão se trata.
        """
        if self.session_id is None:
            return ""
        parts = "contexto", self.session_id, self.user_id, self.company_id, self.epoch
        return hashlib.sha256(":".join(map(str, parts)).encode()).hexdigest()[:32]

    def identity(self) -> Identity:
        """O único caminho entre uma sessão e os dados de uma empresa."""
        if self.step is not Step.READY or self.user_id is None or self.company_id is None:
            raise SessionIncomplete(self.step)
        mark = None if self.session_id is None else SessionMark(self.session_id, self.epoch)
        return Identity(self.user_id, self.company_id, mark=mark)

    @property
    def password_is_recent(self) -> bool:
        """Cobre o segundo fator: cada sessão o pede de novo, sempre depois da senha."""
        return self.step.alive and self.since_password is not None and self.since_password <= RECENT_PASSWORD


@dataclass(frozen=True)
class OpenedSession:
    step: Step
    # Fora do repr, como o código de um convite. Só deve ir para o cookie.
    token: str = field(repr=False)


async def open_session(
    database: Database, settings: AccessSettings, email: str, password: str, *, previous: str = ""
) -> OpenedSession:
    """Confere a senha e abre uma sessão, na mesma transação que confirma a senha.

    `previous` é o código que o navegador já tinha: aquela sessão é encerrada junto, seja de quem for. Uma
    senha errada não a encerra.
    """
    confirmed = await confirm_password(database, email, password)
    return await _open(database, settings, confirmed, previous)


async def confirm_identity(
    database: Database, settings: AccessSettings, token: str, password: str, company_id: uuid.UUID | None = None
) -> OpenedSession:
    """A senha de novo, para quem já entrou: uma sessão nova no lugar desta, com outro código e outro prazo.

    A pessoa sai da sessão, nunca do pedido. `company_id` é onde ela quer continuar; se não puder, a etapa
    é `COMPANY`. Quem tem o segundo fator o apresenta de novo: a etapa é `SECOND_FACTOR`. Se a sessão for
    encerrada durante a conferência, nenhuma nova é aberta.
    """
    if not is_token(token):
        raise SessionIncomplete(Step.NONE)
    with passwords.slot():
        async with database.transaction() as session:
            statement = text("SELECT * FROM begin_reauthentication(:token, :idle, :seller_idle)")
            attempt = (await session.execute(statement, {"token": hash_token(token), **limits(settings)})).one()
        step = Step(attempt.step)
        if not (step.identified or step is Step.ENROLLMENT):
            raise SessionIncomplete(step)
        confirmed = await check_attempt(database, Purpose.REAUTHENTICATION, attempt.email, attempt, password)
    return await _open(database, settings, confirmed, token, renewing=True, company_id=company_id)


async def _open(
    database: Database,
    settings: AccessSettings,
    confirmed: ConfirmedPassword,
    previous: str,
    *,
    renewing: bool = False,
    company_id: uuid.UUID | None = None,
) -> OpenedSession:
    token, token_hash = new_token()
    correlation = uuid.uuid4()
    async with database.transaction() as session:
        result = await session.scalar(
            text(
                "SELECT open_session(:email, :verified, :renewed, :started, :token, :previous, :renewing, :company, "
                ":hours, :idle, :seller_idle, :correlation)"
            ),
            {
                "email": confirmed.email,
                "verified": confirmed.verified,
                "renewed": confirmed.renewed,
                "started": confirmed.started_at,
                "token": token_hash,
                "previous": hash_token(previous) if is_token(previous) else None,
                "renewing": renewing,
                "company": company_id,
                "hours": settings.session_hours,
                "correlation": correlation,
                **limits(settings),
            },
        )
    if result is None:  # a senha ou a conta mudou durante o cálculo
        raise SignInRefused(purpose=Purpose.REAUTHENTICATION if renewing else Purpose.SIGN_IN)
    step = Step(result)
    if not step.alive:
        raise SessionIncomplete(step)
    logger.info("Sessão aberta: etapa=%s correlacao=%s", step, correlation)
    return OpenedSession(step, token)


def limits(settings: AccessSettings) -> dict[str, int]:
    return {"idle": settings.idle_minutes, "seller_idle": settings.seller_idle_minutes}


async def read_session(
    database: Database, settings: AccessSettings, token: str, *, activity: bool = True
) -> CurrentSession:
    """`activity` diz se esta requisição é da pessoa. Uma consulta automática da página não é."""
    if not is_token(token):
        return CurrentSession(Step.NONE)
    async with database.transaction() as session:
        statement = text("SELECT * FROM read_session(:token, :activity, :idle, :seller_idle)")
        values = {"token": hash_token(token), "activity": activity, **limits(settings)}
        found = (await session.execute(statement, values)).one()
    step = Step(found.step)
    if not step.alive:
        return CurrentSession(step)
    since = timedelta(seconds=found.confirmed_seconds)
    known = CurrentSession(
        step, found.session_id, found.user_id, expires_at=found.expires_at, since_password=since, epoch=found.epoch
    )
    if not step.identified:
        return known
    return replace(known, company_id=found.company_id, role=Role(found.role) if found.role else None)


async def current_access(database: Database, settings: AccessSettings, current: CurrentSession) -> Access | None:
    """O que a pessoa desta sessão pode fazer agora na empresa em que está. None se a sessão já não vale.

    Pergunta pela sessão, e não pelo cookie: serve também ao que continua depois da requisição que o começou, como
    a conexão com o Bling, e à conferência depois de uma espera longa.
    """
    async with database.transaction() as session:
        found = (
            await session.execute(
                text("SELECT * FROM session_access(:session, :user, :company, :epoch, :idle, :seller_idle)"),
                {
                    "session": current.session_id,
                    "user": current.user_id,
                    "company": current.company_id,
                    "epoch": current.epoch,
                    **limits(settings),
                },
            )
        ).one()
    if found.role is None or current.user_id is None or current.company_id is None:
        return None
    extras = {Permission.VIEW_COSTS: found.can_view_costs, Permission.CURATE: found.can_curate}
    return Access(
        user_id=current.user_id,
        company_id=current.company_id,
        role=Role(found.role),
        units=frozenset(found.units),
        extras=frozenset(permission for permission, given in extras.items() if given),
    )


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
                **limits(settings),
            },
        )
    if result == "refused":
        logger.warning("Empresa recusada para a sessão: correlacao=%s", correlation)
        return None
    if result == "reauthenticate":
        logger.warning("Empresa pede nova autenticação: correlacao=%s", correlation)
        raise ReauthenticationRequired()
    step = Step(result)
    if not step.identified:
        raise SessionIncomplete(step)  # nada mudou: o código novo não foi gravado
    return OpenedSession(step, replacement)


async def close_session(database: Database, settings: AccessSettings, token: str) -> SignOut:
    """Encerra a sessão deste código, mesmo que outra aba o tenha trocado há menos de dois minutos.

    Quem chama apaga o cookie em qualquer resposta.
    """
    if not is_token(token):
        return SignOut.NONE
    async with database.transaction() as session:
        statement = text("SELECT close_session(:token, :idle, :seller_idle, :correlation)")
        values = {"token": hash_token(token), "correlation": uuid.uuid4(), **limits(settings)}
        return SignOut(await session.scalar(statement, values))


async def close_all_sessions(database: Database, settings: AccessSettings, token: str) -> int:
    """Encerra todas as sessões da pessoa, em qualquer empresa, inclusive esta. Devolve quantas valiam.

    Só o código atual serve. Sem ele, nada é encerrado e a recusa é explícita: zero pareceria um sucesso.
    """
    if not is_token(token):
        raise SessionIncomplete(Step.NONE)
    async with database.transaction() as session:
        statement = text("SELECT * FROM close_all_sessions(:token, :idle, :seller_idle, :correlation)")
        values = {"token": hash_token(token), "correlation": uuid.uuid4(), **limits(settings)}
        found = (await session.execute(statement, values)).one()
    if found.step == "replaced":
        raise CodeReplaced()
    step = Step(found.step)
    if not step.identified:
        raise SessionIncomplete(step)
    return found.total
