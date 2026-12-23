"""Conexões, transações e falhas do banco. Nenhuma consulta de negócio fica aqui."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import DatabaseConfigurationError, DatabaseSettings, load_database_settings
from app.runtime import loop_supports_database

logger = logging.getLogger("uvicorn.error")

POOL_TIMEOUT_SECONDS = 5  # espera por uma conexão livre antes de desistir
READY_TIMEOUT_SECONDS = 3
# Classes de erro do PostgreSQL que significam "sem servidor agora", e não um erro da consulta:
# 08 conexão, 57P desligamento ou inicialização, 53300 conexões esgotadas.
_UNAVAILABLE_CODES = ("08", "57P", "53300")


class DatabaseUnavailable(Exception):
    """O banco não respondeu. Não carrega o erro original, que traz endereço e usuário."""

    def __init__(self) -> None:
        super().__init__("Banco de dados indisponível.")


def _is_unavailable(error: SQLAlchemyError) -> bool:
    if isinstance(error, PoolTimeout):
        return True
    if not isinstance(error, DBAPIError):
        return False
    code = getattr(error.orig, "sqlstate", None)
    # Sem código, o erro veio do cliente: conexão recusada, caída ou com tempo esgotado.
    return error.connection_invalidated or code is None or code.startswith(_UNAVAILABLE_CODES)


class Database:
    """Um pool por processo. Criar não conecta: a API sobe mesmo com o banco fora do ar."""

    def __init__(self, settings: DatabaseSettings) -> None:
        self.engine = create_async_engine(
            settings.url(),
            connect_args=settings.connect_args("bling-ai"),
            pool_size=settings.pool_size,
            max_overflow=0,  # teto firme: o servidor tem um número limitado de conexões
            pool_timeout=POOL_TIMEOUT_SECONDS,
            pool_recycle=1800,
            pool_pre_ping=True,  # troca em silêncio as conexões perdidas em um reinício do banco
            hide_parameters=True,  # os valores das consultas não entram em erros nem em logs
        )
        # Sem expirar ao confirmar, um objeto continua legível depois da transação.
        self._sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncSession]:
        """Confirma ao sair do bloco; qualquer exceção desfaz tudo."""
        try:
            async with self._sessions() as session, session.begin():
                yield session
        except SQLAlchemyError as exc:
            if _is_unavailable(exc):
                raise DatabaseUnavailable() from None
            raise

    async def is_available(self) -> bool:
        try:
            async with asyncio.timeout(READY_TIMEOUT_SECONDS), self.transaction() as session:
                await session.execute(text("SELECT 1"))
        except (DatabaseUnavailable, TimeoutError):
            return False
        return True

    async def close(self) -> None:
        await self.engine.dispose()


def open_database() -> Database | None:
    """None se o banco não puder ser usado; o motivo vai para o log e o resto da API funciona."""
    try:
        settings = load_database_settings()
    except DatabaseConfigurationError as exc:
        logger.error("Banco de dados: %s", exc)
        return None
    if settings is None:
        logger.warning("Banco de dados: não configurado. As funções que não dependem dele seguem ativas.")
        return None
    if not loop_supports_database():
        logger.error("Banco de dados: inicie o Uvicorn com --loop app.runtime:new_event_loop.")
        return None
    return Database(settings)


@asynccontextmanager
async def database_lifespan(app: FastAPI) -> AsyncIterator[None]:
    database = app.state.database = open_database()
    try:
        yield
    finally:
        app.state.database = None
        if database is not None:
            await database.close()


def install_database(app: FastAPI) -> None:
    app.state.database = None

    @app.exception_handler(DatabaseUnavailable)
    async def unavailable(_: Request, exc: DatabaseUnavailable) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=503)

    @app.get("/ready", responses={503: {"description": "Banco de dados indisponível"}})
    async def ready() -> JSONResponse:
        """Diz se o banco responde. `/health` continua informando só que o processo está vivo."""
        database: Database | None = app.state.database
        available = database is not None and await database.is_available()
        return JSONResponse({"status": "OK" if available else "UNAVAILABLE"}, status_code=200 if available else 503)
