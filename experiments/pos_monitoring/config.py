"""Configuração do experimento, em um `.env` próprio e desligada por padrão."""

from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).parent
ENV_FILE = ROOT / ".env"

# Produtos do modo simulado. Os zeros à esquerda fazem parte do código.
SIMULATED_TRIGGER = "00010-FICT"
SIMULATED_SUGGESTION = "00020-FICT"


class PosSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="POS_", env_file_encoding="utf-8", extra="ignore")

    mode: Literal["off", "simulated", "real"] = "off"

    webhook_port: int = 8100  # a única que pode ser exposta por um túnel
    panel_port: int = 8101
    device_port: int = 8102

    bling_client_id: str = ""
    bling_client_secret: SecretStr = SecretStr("")
    company_id: str = ""  # vazio: lido do Bling depois da autorização

    # Par de produtos autorizado pela empresa. Sem ele, o experimento só observa.
    trigger_code: str = ""
    suggestion_code: str = ""
    suggestion_text: str = Field(default="Considere oferecer o produto complementar.", max_length=160)

    # Nomes, como aparecem no Bling, das situações de uma venda ainda aberta no caixa.
    active_statuses: str = "Em aberto"
    inactivity_minutes: float = Field(default=20, gt=0)
    notice_ttl_seconds: float = Field(default=60, gt=0)
    experiment_hours: float = Field(default=8, gt=0, le=24)
    # O limite do Bling é de 3 por segundo para a conta inteira, somando todas as integrações.
    requests_per_second: float = Field(default=2, gt=0, le=3)

    # Só para o teste de carga: Bling simulado em outro processo desta máquina.
    simulator_url: str = ""
    simulated_sellers: int = Field(default=2, ge=1, le=50)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.mode == "real":
            if not self.bling_client_id or not self.bling_client_secret.get_secret_value():
                raise ValueError("preencha POS_BLING_CLIENT_ID e POS_BLING_CLIENT_SECRET")
            if self.simulator_url:
                raise ValueError("POS_SIMULATOR_URL só vale no modo simulado")
        elif self.simulator_url and urlsplit(self.simulator_url).hostname != "127.0.0.1":
            raise ValueError("POS_SIMULATOR_URL precisa apontar para 127.0.0.1")
        if bool(self.trigger_code) != bool(self.suggestion_code):
            raise ValueError("preencha POS_TRIGGER_CODE e POS_SUGGESTION_CODE juntos")
        if self.trigger_code and self.trigger_code == self.suggestion_code:
            raise ValueError("POS_TRIGGER_CODE e POS_SUGGESTION_CODE precisam ser diferentes")
        if self.mode == "simulated" and not self.trigger_code:
            self.trigger_code, self.suggestion_code = SIMULATED_TRIGGER, SIMULATED_SUGGESTION
        return self
