"""Segundo fator: cadastrar, apresentar, trocar e remover. Desenho em docs/ACCOUNT_SECURITY.md.

Tudo acontece na sessão da própria pessoa. O segredo é aberto aqui, só durante a conferência, e o banco grava
qual intervalo foi usado: o mesmo código não serve duas vezes, nem em dois processos ao mesmo tempo.
"""

import logging
import uuid
from dataclasses import dataclass, field

from sqlalchemy import Row, text

from app.access.accounts import TooManyAttempts
from app.access.factor_codes import (
    Enrollment,
    Presented,
    counter_at,
    describe,
    hash_recovery_code,
    matching_counter,
    new_recovery_codes,
    new_secret,
    read_code,
)
from app.access.factor_keys import FactorKeys
from app.access.sessions import OpenedSession, SessionIncomplete, Step, limits
from app.access.tokens import hash_token, is_token, new_token
from app.config import AccessSettings
from app.database.engine import Database
from app.jobs.mail import queue_mail

logger = logging.getLogger("app.access")


SUSPENDED = (
    "O aplicativo foi suspenso depois de muitas tentativas. Entre com um código de emergência e cadastre-o de novo. "
    "Se não tiver mais nenhum, fale com quem administra a empresa."
)


class FactorRefused(Exception):
    """O código não serve. `seconds` é a espera antes da próxima tentativa."""

    def __init__(self, message: str = "Código incorreto. Confira o aplicativo e tente de novo.", seconds: int = 0):
        self.seconds = seconds
        super().__init__(message)


class CodeAlreadyUsed(FactorRefused):
    def __init__(self) -> None:
        super().__init__("Este código já foi usado. Espere o aplicativo mostrar o próximo.")


class ProofNeeded(Exception):
    """Mexer na proteção da conta pede a senha, e o fator, digitados há pouco."""

    def __init__(self) -> None:
        super().__init__("Confirme sua senha para continuar.")


class FactorChange(Exception):
    """O pedido não se aplica à situação da conta. A mensagem diz por quê."""


@dataclass(frozen=True)
class Protected:
    """Uma sessão que passou a ter o fator, e os códigos de emergência, que só aparecem aqui."""

    opened: OpenedSession
    recovery_codes: list[str] = field(repr=False)


@dataclass(frozen=True)
class FactorState:
    enabled: bool
    required: bool
    codes_left: int
    codes_saved: bool


async def _call(session, call: str, token: str, settings: AccessSettings, **values: object) -> Row:
    """Uma função do banco sobre a sessão deste código. SessionIncomplete se a etapa não for a certa."""
    values |= {"token": hash_token(token), **limits(settings)}
    found = (await session.execute(text(f"SELECT * FROM {call}"), values)).one()  # noqa: S608 (texto fixo)
    if "outcome" in found._fields and found.outcome is None:
        raise SessionIncomplete(Step(found.step))
    return found


def _require_token(token: str) -> None:
    if not is_token(token):
        raise SessionIncomplete(Step.NONE)


def find_counter(keys: FactorKeys, attempt: Row, presented: Presented) -> int | None:
    """O intervalo do código digitado, ou None se ele estiver errado. FactorUnavailable sem a chave."""
    secret = keys.open(attempt.person, attempt.key_version, attempt.secret)
    return matching_counter(secret, presented.digits, counter_at(attempt.started_at))


async def present(
    database: Database, settings: AccessSettings, token: str, typed: str, *, lost: bool = False
) -> OpenedSession:
    """O código do aplicativo, ou um de emergência, na etapa SECOND_FACTOR. O código da sessão muda.

    `lost`: a pessoa perdeu o aparelho. Com um código de emergência, o aplicativo antigo é suspenso, as outras
    sessões terminam, e esta vai para `ENROLLMENT`: nada da empresa aparece antes do novo cadastro.
    """
    _require_token(token)
    presented = read_code(typed)
    if presented is None:
        raise FactorRefused("Digite os seis números do aplicativo ou um código de emergência completo.")
    if lost and presented.recovery is None:
        raise FactorRefused("Para cadastrar outro aparelho, digite um código de emergência.")
    kind = "app" if presented.digits else "recovery"
    async with database.transaction() as session:
        attempt = await _call(
            session, "begin_factor_check(:token, :typed, :idle, :seller_idle)", token, settings, typed=kind
        )
    if attempt.wait_seconds is None:
        raise SessionIncomplete(Step(attempt.step))
    if attempt.suspended:
        raise FactorRefused(SUSPENDED)
    if attempt.wait_seconds > 0:
        raise TooManyAttempts(attempt.wait_seconds)
    # Sem a chave, a tentativa reservada vence sozinha: um defeito do servidor não conta como erro da pessoa.
    counter = find_counter(settings.keys(), attempt, presented) if presented.digits else None
    replacement, replacement_hash = new_token()
    correlation = uuid.uuid4()
    async with database.transaction() as session:
        found = await _call(
            session,
            "finish_factor_check(:token, :new, :factor, :counter, :recovery, :lost, :started, :idle, :seller_idle, "
            ":correlation)",
            token,
            settings,
            new=replacement_hash,
            factor=attempt.factor,
            counter=counter,
            recovery=presented.recovery,
            lost=lost,
            started=attempt.started_at,
            correlation=correlation,
        )
        if found.message is not None:
            await queue_mail(session, found.message)
    if found.outcome == "reused":
        raise CodeAlreadyUsed()
    if found.outcome == "suspended":
        raise FactorRefused(SUSPENDED)
    if found.outcome != "proven":
        logger.warning("Segundo fator recusado: correlacao=%s", correlation)
        if found.limit_reached:
            logger.warning("Segundo fator com cem recusas seguidas ou mais: correlacao=%s", correlation)
        raise FactorRefused(seconds=found.wait_seconds)
    return OpenedSession(Step(found.step), replacement)


async def start(database: Database, settings: AccessSettings, token: str, person: uuid.UUID) -> Enrollment:
    """Uma chave nova para o aplicativo, que só passa a valer em `activate`. A que estava pendente some."""
    _require_token(token)
    secret = new_secret()
    version, sealed = settings.keys().seal(person, secret)
    async with database.transaction() as session:
        found = await _call(
            session,
            "start_factor(:token, :person, :secret, :version, :idle, :seller_idle)",
            token,
            settings,
            person=person,
            secret=sealed,
            version=version,
        )
    if found.outcome == "stale":
        raise ProofNeeded()
    return describe(secret, found.email)


_START_AGAIN = "Este cadastro venceu ou foi recomeçado. Gere outra chave."


async def activate(database: Database, settings: AccessSettings, token: str, typed: str) -> Protected:
    """O primeiro código prova que o aplicativo guardou a chave. As outras sessões da pessoa terminam."""
    _require_token(token)
    presented = read_code(typed)
    async with database.transaction() as session:
        pending = await _call(session, "pending_factor(:token, :idle, :seller_idle)", token, settings)
    if Step(pending.step) not in (Step.ENROLLMENT, Step.READY):
        raise SessionIncomplete(Step(pending.step))
    if pending.factor is None:
        raise FactorChange(_START_AGAIN)
    # Sem contagem de tentativas: quem está aqui já viu a chave, e adivinhar o código não daria nada a mais.
    counter = find_counter(settings.keys(), pending, presented) if presented and presented.digits else None
    if counter is None:
        raise FactorRefused("Código incorreto. Confira se o celular está com a hora automática e tente de novo.")
    codes = new_recovery_codes()
    replacement, replacement_hash = new_token()
    async with database.transaction() as session:
        found = await _call(
            session,
            "activate_factor(:token, :new, :factor, :counter, :codes, :idle, :seller_idle, :correlation)",
            token,
            settings,
            new=replacement_hash,
            factor=pending.factor,
            counter=counter,
            codes=[hash_recovery_code(code) for code in codes],
            correlation=uuid.uuid4(),
        )
        if found.message is not None:
            await queue_mail(session, found.message)
    if found.outcome == "expired":
        raise FactorChange(_START_AGAIN)
    return Protected(OpenedSession(Step(found.step), replacement), codes)


async def renew_codes(database: Database, settings: AccessSettings, token: str) -> list[str]:
    """Dez códigos novos. Os anteriores, usados ou não, deixam de valer."""
    _require_token(token)
    codes = new_recovery_codes()
    async with database.transaction() as session:
        found = await _call(
            session,
            "renew_recovery_codes(:token, :codes, :idle, :seller_idle, :correlation)",
            token,
            settings,
            codes=[hash_recovery_code(code) for code in codes],
            correlation=uuid.uuid4(),
        )
        if found.message is not None:
            await queue_mail(session, found.message)
    _explain(found.outcome)
    return codes


async def remove(database: Database, settings: AccessSettings, token: str) -> OpenedSession:
    """Só para quem não é obrigado a ter o fator em nenhuma empresa."""
    _require_token(token)
    replacement, replacement_hash = new_token()
    async with database.transaction() as session:
        found = await _call(
            session,
            "remove_factor(:token, :new, :idle, :seller_idle, :correlation)",
            token,
            settings,
            new=replacement_hash,
            correlation=uuid.uuid4(),
        )
        if found.message is not None:
            await queue_mail(session, found.message)
    _explain(found.outcome)
    return OpenedSession(Step(found.step), replacement)


def _explain(outcome: str) -> None:
    if outcome == "stale":
        raise ProofNeeded()
    if outcome == "none":
        raise FactorChange("Esta conta não tem a verificação em duas etapas ativa.")
    if outcome == "required":
        raise FactorChange("O seu perfil em uma das empresas exige a verificação em duas etapas. Você pode trocá-la.")


async def confirm_saved(database: Database, settings: AccessSettings, token: str) -> None:
    """A pessoa disse que guardou os códigos. Sem isto, a página continua lembrando."""
    _require_token(token)
    async with database.transaction() as session:
        statement = text("SELECT confirm_recovery_codes(:token, :idle, :seller_idle)")
        step = Step(await session.scalar(statement, {"token": hash_token(token), **limits(settings)}))
    if not step.identified:
        raise SessionIncomplete(step)


async def factor_state(database: Database, person: uuid.UUID) -> FactorState:
    async with database.transaction() as session:
        row = (await session.execute(text("SELECT * FROM factor_state(:person)"), {"person": person})).one()
    return FactorState(row.enabled, row.required, row.codes_left, row.codes_saved)
