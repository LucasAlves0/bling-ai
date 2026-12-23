"""Conexões, transações e falhas do banco. Nenhuma consulta de negócio fica aqui."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import ApiDatabase, DatabaseConfigurationError, DatabaseSettings, load_database_settings
from app.database.errors import DatabaseError, DatabaseFailure, DatabaseUnavailable, hide_values, translate
from app.runtime import loop_supports_database

logger = logging.getLogger("uvicorn.error")

POOL_TIMEOUT_SECONDS = 5  # espera por uma conexão livre antes de desistir
READY_TIMEOUT_SECONDS = 3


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
        hide_values(self.engine.sync_engine)
        # Sem expirar ao confirmar, um objeto continua legível depois da transação.
        self._sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncSession]:
        """Confirma ao sair do bloco; qualquer exceção desfaz tudo. Erros do banco saem sem valores."""
        try:
            async with self._sessions() as session, session.begin():
                yield session
        except SQLAlchemyError as exc:
            raise translate(exc) from None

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
        settings = load_database_settings(ApiDatabase)
    except DatabaseConfigurationError as exc:
        logger.error("Banco de dados: %s", exc)
        return None
    if settings is None:
        logger.warning(
            "Banco de dados: não configurado (%s). O que não depende dele segue ativo.", ApiDatabase.credential_variable
        )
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


def _http_status(error: DatabaseError) -> int:
    if isinstance(error, DatabaseUnavailable):
        return 503
    code = error.sqlstate or "" if isinstance(error, DatabaseFailure) and not error.internal else ""
    if code in ("23505", "23503", "23001"):
        return 409
    return 422 if code.startswith(("22", "23")) else 500


def install_database(app: FastAPI) -> None:
    app.state.database = None

    async def explain(_: Request, exc: Exception) -> JSONResponse:
        error = exc if isinstance(exc, DatabaseError) else translate(exc)
        logger.error("Banco de dados: %s", error.diagnosis)
        body = {"detail": str(error), "ocorrencia": error.reference}
        return JSONResponse(body, status_code=_http_status(error))

    # As duas últimas são uma rede de proteção para código que não use `Database.transaction`.
    for kind in (DatabaseError, SQLAlchemyError, psycopg.Error):
        app.add_exception_handler(kind, explain)

    @app.get("/ready", responses={503: {"description": "Banco de dados indisponível"}})
    async def ready() -> JSONResponse:
        """Diz se o banco responde. `/health` continua informando só que o processo está vivo."""
        database: Database | None = app.state.database
        available = database is not None and await database.is_available()
        return JSONResponse({"status": "OK" if available else "UNAVAILABLE"}, status_code=200 if available else 503)
