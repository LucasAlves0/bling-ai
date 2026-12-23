"""Erros do banco sem os valores que os causaram.

O PostgreSQL cita o dado recusado: "Key (email)=(ana@…) already exists". O texto é trocado assim
que o erro nasce, então nem um traceback inesperado o mostra. Ficam a categoria, o código do
PostgreSQL, a restrição e uma ocorrência, que liga a resposta HTTP à linha do log.
"""

import secrets

import psycopg
from sqlalchemy import Engine, event
from sqlalchemy.engine import ExceptionContext
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeout

# Classes de erro que significam "sem servidor agora", e não um erro da consulta:
# 08 conexão, 57P desligamento ou inicialização, 53300 conexões esgotadas.
_UNAVAILABLE_CODES = ("08", "57P", "53300")
_CATEGORIES = {
    "23505": "registro repetido",
    "23503": "registro relacionado inexistente ou em uso",
    "23001": "registro em uso",
    "23502": "campo obrigatório vazio",
    "23514": "valor fora da regra",
    "22": "valor em formato inválido",
    "42501": "permissão negada",
    "42": "estrutura diferente da esperada",
    "40": "conflito entre operações simultâneas",
    "55P03": "registro bloqueado por outra operação",
    "57014": "tempo esgotado",
}


class DatabaseError(Exception):
    """Base dos erros que podem ser mostrados e registrados."""

    def __init__(self, message: str, diagnosis: str) -> None:
        self.reference = secrets.token_hex(6)
        self.diagnosis = f"{diagnosis} ocorrencia={self.reference}"  # para o log
        super().__init__(message)


class DatabaseUnavailable(DatabaseError):
    """O banco não respondeu."""

    def __init__(self, sqlstate: str | None = None) -> None:
        super().__init__("Banco de dados indisponível.", f"indisponível sqlstate={sqlstate or '-'}")


class DatabaseFailure(DatabaseError):
    """O banco respondeu e recusou."""

    internal = False  # True quando quem fez o pedido não tem o que corrigir

    def __init__(self, sqlstate: str | None = None, constraint: str | None = None, kind: str = "-") -> None:
        code = sqlstate or ""
        self.sqlstate, self.constraint = sqlstate, constraint
        self.category = _CATEGORIES.get(code) or _CATEGORIES.get(code[:2]) or "erro inesperado"
        diagnosis = f"{self.category} tipo={kind} sqlstate={sqlstate or '-'} restricao={constraint or '-'}"
        super().__init__(f"O banco recusou a operação: {self.category}.", diagnosis)

    @property
    def needs_setup(self) -> bool:
        """Falta uma migração ou uma permissão: tentar de novo não resolve."""
        return (self.sqlstate or "").startswith("42")


def translate(error: BaseException | None) -> DatabaseError:
    """Aceita erros do SQLAlchemy e do psycopg."""
    if isinstance(error, PoolTimeout):
        return DatabaseUnavailable()
    original = error.orig if isinstance(error, DBAPIError) else error
    if isinstance(original, psycopg.Error):
        code = original.sqlstate
        lost = isinstance(error, DBAPIError) and error.connection_invalidated
        # Sem código, um erro operacional veio do cliente: conexão recusada, caída ou com tempo esgotado.
        if lost or (code or "").startswith(_UNAVAILABLE_CODES):
            return DatabaseUnavailable(code)
        if code is None and isinstance(original, psycopg.OperationalError):
            return DatabaseUnavailable()
        return DatabaseFailure(code, original.diag.constraint_name, type(original).__name__)
    return DatabaseFailure(kind=type(original).__name__)


def _remove_values(context: ExceptionContext) -> None:
    original = context.original_exception
    code = getattr(original, "sqlstate", None)
    safe = f"detalhes omitidos (sqlstate={code or '-'})"
    original.args = (safe,)
    if context.sqlalchemy_exception is not None:
        context.sqlalchemy_exception.args = (f"{type(original).__name__}: {safe}",)


def hide_values(engine: Engine) -> None:
    """Vale para tudo o que passar por esta engine, mesmo sem `Database.transaction`."""
    event.listen(engine, "handle_error", _remove_values)
