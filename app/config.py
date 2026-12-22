from pathlib import Path

from pydantic import Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict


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
