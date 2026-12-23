from pathlib import Path
from typing import Literal, Self

from pydantic import Field, SecretStr, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    bling_base_url: str
    bling_access_token: str

    # O mesmo .env guarda variáveis de outras classes; sem "ignore", elas seriam um erro.
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


class ModelSettings(BaseSettings):
    """Acesso ao modelo de linguagem, separado para não ser exigido pelas demais rotas."""

    openai_api_key: SecretStr = Field(min_length=1)
    openai_model: str = Field(min_length=1)

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


def load_model_settings(env_file: str | Path | None = ".env") -> ModelSettings | None:
    """None se faltar alguma variável; o erro do Pydantic não é propagado."""
    try:
        return ModelSettings(_env_file=env_file)
    except ValidationError:
        return None


class DatabaseConfigurationError(Exception):
    """Diz qual variável está errada, nunca o valor lido."""


class DatabaseSettings(BaseSettings):
    """PostgreSQL. O compose.yaml lê as mesmas variáveis, então a senha é escrita em um só lugar."""

    environment: Literal["development", "test", "production"] = Field("development", validation_alias="APP_ENV")
    host: str = Field("127.0.0.1", min_length=1)
    port: int = Field(5433, ge=1, le=65535)
    db: str = Field("bling_ai", min_length=1)
    user: str = Field("bling_ai", min_length=1)
    password: SecretStr = Field(min_length=1)
    sslmode: Literal["disable", "prefer", "require", "verify-full"] = "prefer"
    pool_size: int = Field(5, ge=1, le=50)

    model_config = SettingsConfigDict(
        env_prefix="POSTGRES_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
        populate_by_name=True,
    )

    @model_validator(mode="after")
    def _protect_production(self) -> Self:
        # "require" cifra, mas não confere com quem está falando.
        if self.environment == "production" and self.sslmode != "verify-full":
            raise ValueError("em produção, POSTGRES_SSLMODE precisa ser verify-full")
        return self

    def url(self, database: str | None = None) -> URL:
        """Montada por partes: uma senha com @ ou / não quebra o endereço, e `str()` a esconde."""
        return URL.create(
            "postgresql+psycopg",
            username=self.user,
            password=self.password.get_secret_value(),
            host=self.host,
            port=self.port,
            database=database or self.db,
        )

    def connection(self, application_name: str, database: str | None = None) -> dict[str, str | int]:
        """Os mesmos dados de `url`, para quem usa o psycopg diretamente."""
        return {
            "host": self.host,
            "port": self.port,
            "dbname": database or self.db,
            "user": self.user,
            "password": self.password.get_secret_value(),
            **self.connect_args(application_name),
        }

    def connect_args(self, application_name: str) -> dict[str, str | int]:
        return {
            "sslmode": self.sslmode,
            "connect_timeout": 5,
            "application_name": application_name,
            # As tabelas da fila ficam no esquema "fila". O fuso fixo evita depender do servidor.
            "options": "-c search_path=public,fila -c timezone=UTC -c statement_timeout=30s "
            "-c idle_in_transaction_session_timeout=60s",
        }


def load_database_settings(env_file: str | Path | None = ".env") -> DatabaseSettings | None:
    """None se a senha não foi preenchida; erro se algo foi preenchido errado."""
    try:
        return DatabaseSettings(_env_file=env_file)
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_url=False, include_context=False)
        if all(error["loc"] == ("password",) for error in errors):
            return None
        fields = sorted({str(error["loc"][0]) if error["loc"] else error["msg"] for error in errors})
    names = ", ".join("APP_ENV" if f == "APP_ENV" else f"POSTGRES_{f.upper()}" if f.islower() else f for f in fields)
    raise DatabaseConfigurationError(f"configuração inválida ({names}).")
