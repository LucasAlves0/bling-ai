"""Quem é a pessoa: confere e-mail e senha. Abrir uma sessão é com app/access/sessions.py."""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from email_validator import EmailNotValidError, validate_email
from sqlalchemy import Row, text

from app.access import passwords
from app.database.engine import Database

logger = logging.getLogger("app.access")


class Purpose(StrEnum):
    """Contagens separadas: errar de propósito no login não impede quem já entrou de confirmar a senha."""

    SIGN_IN = "sign_in"
    REAUTHENTICATION = "reauthentication"


class InvalidEmail(ValueError):
    def __init__(self) -> None:
        super().__init__("O e-mail não está em um formato válido.")


class SignInRefused(Exception):
    """A mesma mensagem para conta inexistente, bloqueada, sem senha ou com a senha errada."""

    def __init__(self, seconds: int = 0, purpose: Purpose = Purpose.SIGN_IN) -> None:
        self.seconds = seconds  # a espera que esta recusa abriu
        super().__init__("E-mail ou senha incorretos." if purpose is Purpose.SIGN_IN else "Senha incorreta.")


class TooManyAttempts(Exception):
    def __init__(self, seconds: int) -> None:
        self.seconds = seconds
        super().__init__(f"Muitas tentativas. Espere {seconds} s antes de tentar de novo.")


def normalize_email(email: str) -> str:
    try:
        return validate_email(email.strip(), check_deliverability=False).normalized.lower()
    except EmailNotValidError:
        raise InvalidEmail() from None  # o texto original repete o que foi digitado


@dataclass(frozen=True)
class ConfirmedPassword:
    """A senha conferiu com o hash guardado. Quem concluir precisa conferir se ele ainda é o mesmo."""

    email: str
    verified: str = field(repr=False)
    renewed: str | None = field(repr=False)  # a mesma senha com o custo de cálculo atual, se mudou
    # Do relógio do banco, antes do cálculo: nada do que demora depois faz a senha parecer mais recente.
    started_at: datetime


async def check_attempt(
    database: Database, purpose: Purpose, email: str, attempt: Row[Any], password: str
) -> ConfirmedPassword:
    """Depois de o banco reservar a tentativa. Chame dentro de `passwords.slot()`.

    A recusa é gravada antes de a pessoa recebê-la. Se o banco falhar aqui, a resposta é um erro
    temporário, e nada conta contra ela: a reserva vence sozinha.
    """
    if attempt.wait_seconds:
        raise TooManyAttempts(attempt.wait_seconds)
    stored = attempt.password_hash
    if not await passwords.verify_password(stored, password):
        correlation = uuid.uuid4()
        async with database.transaction() as session:
            statement = text("SELECT * FROM refuse_password(:purpose, :email, :started, :correlation)")
            values = {"purpose": purpose, "email": email, "started": attempt.started_at, "correlation": correlation}
            refused = (await session.execute(statement, values)).one()
        logger.warning("Senha recusada: uso=%s correlacao=%s", purpose, correlation)
        if refused.limit_reached:
            logger.error("Conta com 100 recusas seguidas ou mais: correlacao=%s", correlation)
        raise SignInRefused(refused.wait_seconds, purpose)
    renewed = await passwords.hash_password(password) if passwords.needs_renewal(stored) else None
    return ConfirmedPassword(email, stored, renewed, attempt.started_at)


async def confirm_password(database: Database, email: str, password: str) -> ConfirmedPassword:
    """A tentativa fica reservada até a recusa ou a entrada; uma interrupção não conta como erro."""
    email = normalize_email(email)
    with passwords.slot():
        async with database.transaction() as session:
            attempt = (await session.execute(text("SELECT * FROM begin_sign_in(:email)"), {"email": email})).one()
        return await check_attempt(database, Purpose.SIGN_IN, email, attempt, password)


async def sign_in(database: Database, email: str, password: str) -> uuid.UUID:
    """O identificador da pessoa, sem abrir uma sessão: para os comandos locais."""
    confirmed = await confirm_password(database, email, password)
    async with database.transaction() as session:
        # Se a senha ou a conta mudou durante o cálculo, não há mais quem entrar.
        person = await session.scalar(
            text("SELECT finish_sign_in(:email, :verified, :renewed)"),
            {"email": confirmed.email, "verified": confirmed.verified, "renewed": confirmed.renewed},
        )
    if person is None:
        raise SignInRefused()
    return person
