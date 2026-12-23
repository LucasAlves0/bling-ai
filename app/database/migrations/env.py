"""Executado pelo Alembic. Roda à parte da API: iniciar a aplicação nunca altera a estrutura."""

from alembic import context
from sqlalchemy import create_engine, text

from app.config import DatabaseConfigurationError, load_database_settings
from app.database.models import Base

# Duas pessoas migrando ao mesmo tempo: a segunda espera a primeira. Número arbitrário e fixo.
_MIGRATION_LOCK = 7_303_001


def _settings():
    # Os testes informam a configuração; pela linha de comando, ela vem do ambiente ou do .env.
    settings = context.config.attributes.get("settings")
    try:
        settings = settings or load_database_settings()
    except DatabaseConfigurationError as exc:
        raise SystemExit(f"Banco de dados: {exc}") from None
    if settings is None:
        raise SystemExit("Banco de dados: preencha POSTGRES_PASSWORD no .env.")
    return settings


def _announce(step, **_) -> None:
    # O Alembic não diz nada quando dá certo. A confirmação só vem ao fim, com a transação.
    print(f"Migração {step.up_revision_id}: {'aplicando' if step.is_upgrade else 'desfazendo'}.")


def run_migrations() -> None:
    settings = _settings()
    # Síncrono de propósito: uma migração é sequencial, e assim não depende do loop de eventos.
    engine = create_engine(
        settings.url(), connect_args=settings.connect_args("bling-ai-migracao"), hide_parameters=True
    )
    try:
        with engine.connect() as connection:
            # Uma alteração que não consegue o bloqueio da tabela desiste, em vez de parar a aplicação.
            connection.execute(text("SET lock_timeout = '10s'"))
            connection.execute(text("SET statement_timeout = 0"))
            # Sem o esquema da fila, que é da biblioteca: a comparação com os modelos o mandaria apagar.
            connection.execute(text("SET search_path = public"))
            connection.commit()
            context.configure(connection=connection, target_metadata=Base.metadata, on_version_apply=_announce)
            # No PostgreSQL a estrutura também é transacional: se um passo falha, nada fica pela metade.
            with context.begin_transaction():
                connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _MIGRATION_LOCK})
                context.run_migrations()
            version = connection.scalar(text("SELECT max(version_num) FROM alembic_version"))
            print(f"Versão do banco: {version or 'nenhuma'}.")
    finally:
        engine.dispose()


if context.is_offline_mode():
    raise SystemExit("O modo offline (--sql) não é usado neste projeto.")
run_migrations()
