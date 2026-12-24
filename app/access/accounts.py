"""Quem é a pessoa: confere e-mail e senha. Abrir uma sessão é com app/access/sessions.py."""

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from email_validator import EmailNotValidError, validate_email
from sqlalchemy import text

from app.access import passwords
from app.database.engine import Database


class InvalidEmail(ValueError):
    def __init__(self) -> None:
        super().__init__("O e-mail não está em um formato válido.")


class SignInRefused(Exception):
    """A mesma mensagem para conta inexistente, bloqueada, sem senha ou com a senha errada."""

    def __init__(self) -> None:
        super().__init__("E-mail ou senha incorretos.")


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


async def confirm_password(database: Database, email: str, password: str) -> ConfirmedPassword:
    """Cada chamada conta como tentativa até alguém concluir a entrada no banco."""
    email = normalize_email(email)
    with passwords.slot():
        async with database.transaction() as session:
            attempt = (await session.execute(text("SELECT * FROM begin_sign_in(:email)"), {"email": email})).one()
        if attempt.wait_seconds:
            raise TooManyAttempts(attempt.wait_seconds)
        stored = attempt.password_hash
        if not await passwords.verify_password(stored, password):
            raise SignInRefused()
        renewed = await passwords.hash_password(password) if passwords.needs_renewal(stored) else None
    return ConfirmedPassword(email, stored, renewed, attempt.started_at)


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
