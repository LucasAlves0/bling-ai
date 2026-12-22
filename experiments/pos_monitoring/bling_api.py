"""Leitura da API REST do Bling: só GET, só quatro caminhos, com limite de ritmo e de tentativas.

Autorização: https://developer.bling.com.br/aplicativos. Os tokens ficam em memória.
"""

import asyncio
import re
import secrets
import time
from contextlib import suppress
from contextvars import ContextVar
from typing import Any
from urllib.parse import urlencode

import httpx

from experiments.pos_monitoring.config import PosSettings
from experiments.pos_monitoring.orders import Snapshot, UnexpectedOrder, normalize, read_order, sales_module_id
from experiments.pos_monitoring.webhook import loads, positive_int

API_URL = "https://api.bling.com.br"
AUTHORIZE_URL = "https://www.bling.com.br/Api/v3/oauth/authorize"
_READABLE = re.compile(
    r"/Api/v3/(pedidos/vendas/[1-9]\d*|situacoes/modulos|situacoes/modulos/[1-9]\d*|empresas/me/dados-basicos)"
)
_RETRY_DELAYS = (0.5, 1.0)  # duas novas tentativas, só para falhas passageiras
_STATE_TTL_SECONDS = 600

# Requisições feitas pela tarefa atual; cada pedido é processado em uma tarefa própria.
task_requests: ContextVar[int] = ContextVar("pos_task_requests", default=0)


class ReadFailed(Exception):
    """Falha com um código fixo. Nunca carrega texto do Bling."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class NotAuthorized(ReadFailed):
    def __init__(self) -> None:
        super().__init__("sem_autorizacao")


class OrderNotFound(ReadFailed):
    def __init__(self) -> None:
        super().__init__("pedido_inexistente")


class RateLimiter:
    """Espaça as requisições. Quem chega depois espera a vez, sem rajadas."""

    def __init__(self, per_second: float) -> None:
        self._interval = 1 / per_second
        self._next = 0.0

    async def wait(self) -> None:
        now = time.monotonic()
        slot = max(now, self._next)
        self._next = slot + self._interval
        await asyncio.sleep(slot - now)


class BlingReader:
    def __init__(self, settings: PosSettings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._settings = settings
        # Uma conexão reaproveitada evita um novo TLS por consulta.
        self._http = httpx.AsyncClient(
            base_url=settings.simulator_url or API_URL,
            transport=transport,
            timeout=httpx.Timeout(10.0, connect=5.0),
            headers={"enable-jwt": "1"},
        )
        self._limiter = RateLimiter(settings.requests_per_second)
        self._access_token: str | None = None
        self._refresh_token: str | None = None
        self._state: tuple[str, float] | None = None
        self._refreshing = asyncio.Lock()
        self._attempts = 0
        self.grant = 0  # número da autorização em vigor; muda quando alguém autoriza de novo
        self.requests = 0
        if settings.mode == "simulated":
            self._access_token = "simulado"  # noqa: S105 (o servidor simulado não confere)

    async def aclose(self) -> None:
        await self._http.aclose()

    # --- autorização ---------------------------------------------------------------

    @property
    def authorized(self) -> bool:
        return self._access_token is not None

    def authorization_url(self) -> str:
        state = secrets.token_urlsafe(32)
        self._state = (state, time.monotonic() + _STATE_TTL_SECONDS)
        query = {"response_type": "code", "client_id": self._settings.bling_client_id, "state": state}
        return f"{AUTHORIZE_URL}?{urlencode(query)}"

    async def finish_authorization(self, code: str, state: str) -> bool:
        """False se o retorno não pertence à autorização iniciada no painel.

        Um `state` errado não consome a tentativa: qualquer página aberta no navegador pode
        chamar este endereço. O certo é consumido antes do primeiro `await`, então dois retornos
        simultâneos não passam os dois.
        """
        if self._state is None:
            return False
        expected, expires_at = self._state
        if time.monotonic() > expires_at:
            self._state = None
            return False
        # A query pode trazer caracteres que não existem em UTF-8 válido.
        if not secrets.compare_digest(state.encode("utf-8", "surrogatepass"), expected.encode()):
            return False
        self._state = None
        self._attempts += 1
        attempt = self._attempts
        tokens = await self._request_token({"grant_type": "authorization_code", "code": code})
        if attempt < self.grant:
            return False  # uma autorização mais nova terminou antes desta
        self.grant = attempt
        self._access_token, self._refresh_token = tokens
        return True

    def forget_authorization(self) -> None:
        self._access_token = self._refresh_token = None

    async def _request_token(self, form: dict[str, str]) -> tuple[str, str]:
        credentials = (self._settings.bling_client_id, self._settings.bling_client_secret.get_secret_value())
        try:
            response = await self._http.post("/Api/v3/oauth/token", data=form, auth=credentials)
            body = response.json() if response.status_code == 200 else {}
        except (httpx.HTTPError, ValueError):
            raise ReadFailed("falha_na_autorizacao") from None
        access, refresh = body.get("access_token"), body.get("refresh_token")
        if not isinstance(access, str) or not isinstance(refresh, str):
            raise ReadFailed("falha_na_autorizacao")
        return access, refresh

    async def _refresh(self, rejected: str) -> None:
        async with self._refreshing:
            if self._access_token != rejected:
                return  # outra consulta já renovou
            grant, tokens = self.grant, (None, None)
            if self._refresh_token is not None:
                with suppress(ReadFailed):
                    form = {"grant_type": "refresh_token", "refresh_token": self._refresh_token}
                    tokens = await self._request_token(form)
            if self.grant != grant:
                return  # alguém autorizou de novo enquanto isso; o resultado antigo não vale
            self._access_token, self._refresh_token = tokens
            if tokens[0] is None:
                raise NotAuthorized()

    # --- consultas -----------------------------------------------------------------

    async def turn(self) -> None:
        """Espera a vez no limite de ritmo; a consulta seguinte é feita com `waited=True`."""
        await self._limiter.wait()

    async def _get(self, path: str, waited: bool = False) -> Any:
        """Conteúdo de `data`. O caminho vem de uma lista fechada: nada aqui consegue escrever."""
        if not _READABLE.fullmatch(path):
            raise ValueError("Caminho não permitido.")
        refreshed = False
        attempt = 0
        while True:
            token = self._access_token
            if token is None:
                raise NotAuthorized()
            if not waited:
                await self._limiter.wait()
            waited = False  # só a primeira tentativa já esperou
            self.requests += 1
            task_requests.set(task_requests.get() + 1)
            try:
                response = await self._http.get(path, headers={"Authorization": f"Bearer {token}"})
                status = response.status_code
            except httpx.HTTPError:
                response, status = None, 0
            if status == 200:
                return self._data(response)
            if status == 404:
                raise OrderNotFound()
            if status == 401 and not refreshed:
                refreshed = True
                await self._refresh(token)
                continue
            if status == 401:
                if self._access_token == token:  # uma autorização nova não é culpada pelo token antigo
                    self.forget_authorization()
                raise NotAuthorized()
            daily = status == 429 and self._is_daily_limit(response)
            if daily or attempt == len(_RETRY_DELAYS) or 400 <= status < 500 and status != 429:
                raise ReadFailed("limite_diario" if daily else "limite" if status == 429 else "bling_indisponivel")
            await asyncio.sleep(_RETRY_DELAYS[attempt])
            attempt += 1

    @staticmethod
    def _data(response: httpx.Response) -> Any:
        try:
            body = loads(response.content)
        except (ValueError, RecursionError):
            body = None
        if not isinstance(body, dict) or "data" not in body:
            raise ReadFailed("resposta_inesperada")
        return body["data"]

    @staticmethod
    def _is_daily_limit(response: httpx.Response) -> bool:
        try:
            return response.json()["error"]["period"] == "day"
        except (ValueError, KeyError, TypeError):
            return False

    async def order(self, order_id: int, waited: bool = False) -> Snapshot:
        try:
            return read_order(await self._get(f"/Api/v3/pedidos/vendas/{order_id}", waited), order_id)
        except UnexpectedOrder:
            raise ReadFailed("resposta_inesperada") from None

    async def statuses(self) -> dict[int, str]:
        """Situações do módulo de vendas da própria conta: nenhum ID é fixo no código."""
        modules = await self._get("/Api/v3/situacoes/modulos")
        module_id = sales_module_id(modules if isinstance(modules, list) else [])
        if module_id is None:
            raise ReadFailed("modulo_de_vendas_nao_identificado")
        rows = await self._get(f"/Api/v3/situacoes/modulos/{module_id}")
        return {
            row["id"]: row["nome"]
            for row in (rows if isinstance(rows, list) else [])
            if isinstance(row, dict) and positive_int(row.get("id")) and normalize(row.get("nome"))
        }

    async def company_id(self) -> str:
        """Só o identificador; CNPJ, nome e e-mail da resposta são descartados."""
        data = await self._get("/Api/v3/empresas/me/dados-basicos")
        company = data.get("id") if isinstance(data, dict) else None
        if not isinstance(company, str) or not company:
            raise ReadFailed("resposta_inesperada")
        return company
