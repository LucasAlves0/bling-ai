"""As conexões com o servidor MCP do Bling, uma por empresa, e a única lista do que pode ser executado nele.

Quem escolhe a empresa é a sessão conferida no servidor (`CompanyUse`, em app/routers/guard.py). Uma empresa
sem conexão não usa a de outra: a resposta é que falta autorizar.
"""

import asyncio
import logging
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import httpx2
from mcp.client import Client
from mcp.client.auth import (
    AuthorizationCodeResult,
    OAuthClientProvider,
    OAuthFlowError,
    OAuthRegistrationError,
    OAuthTokenError,
)
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken
from mcp_types import CallToolResult, Tool
from pydantic import PrivateAttr, ValidationError

from app.bling_failures import Failure, RenewalFailed, describe_failure
from app.config import BlingSettings
from app.integrations.contracts import (
    Authorization,
    AuthorizationStore,
    ConnectionState,
    Superseded,
)
from app.integrations.memory import MemoryAuthorizations
from app.mcp_auth import (
    Attempt,
    AuthorizationInProgress,
    AuthorizationRequired,
    ConnectionChanged,
    ConnectionNotAllowed,
    ConnectionNotConfirmed,
    Delivery,
    InvalidAuthorizationUrl,
    OtherAccount,
    PendingAuthorizations,
    ScopeNotAccepted,
    StagedTokens,
    Starter,
    from_bling,
)

logger = logging.getLogger("uvicorn.error")

BLING_MCP_URL = "https://mcp.bling.com.br/mcp"
QUERY_TIMEOUT_SECONDS = 60
RENEWAL_TIMEOUT_SECONDS = 30

# Únicas ferramentas que a aplicação pode executar. O acesso concedido pode permitir escrita,
# então este controle é o que restringe a aplicação a consultas.
READ_TOOLS = frozenset(
    {
        "listSalesOrders",
        "getSalesOrder",
        "listStatusModules",
        "listStatusModuleTransitions",
    }
)

# Pergunta ao próprio conector de que conta é o acesso. Nenhuma ferramenta conhecida do MCP responde isso
# (docs/decisions/0001-conectores-do-bling.md), então a aplicação não informa uma e a conta fica não provada.
AccountProbe = Callable[[Client], Awaitable[str | None]]


class BlingReader(Protocol):
    """O que uma consulta precisa saber da conexão. Outro conector serviria se devolvesse o mesmo resultado."""

    async def call_read_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult: ...


class _ClientMetadata(OAuthClientMetadata):
    """O SDK troca o escopo pelo que o servidor anuncia. Aqui só passam os que a aplicação aceita pedir."""

    _accepted: frozenset[str] = PrivateAttr(default=frozenset())

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "scope" and value:
            value = " ".join(scope for scope in value.split() if scope in self._accepted)
        super().__setattr__(name, value)


# `offline_access` não dá acesso a dados: é como alguns servidores liberam a renovação.
_ACCEPTED = {
    "read": frozenset({"bling:read", "offline_access"}),
    "read_write": frozenset({"bling:read", "bling:write", "offline_access"}),
}


class _Bearer(httpx2.Auth):
    """Leva o acesso guardado em cada requisição de uma consulta e, se ele for recusado, renova uma vez.

    Não usa o fluxo do SDK, que diante de uma recusa começaria um login: uma consulta nunca abre o navegador.
    """

    def __init__(self, connection: "BlingConnection", authorization: Authorization) -> None:
        self._connection, self._authorization = connection, authorization
        self.failure: Exception | None = None  # a causa real: o SDK pode embrulhar ou trocar a exceção

    async def async_auth_flow(self, request: httpx2.Request) -> AsyncGenerator[httpx2.Request, httpx2.Response]:
        used = self._authorization
        self._sign(request)
        response = yield request
        # Depois da primeira falha, as outras requisições da consulta, como a que a encerra, só a repetiriam.
        if response.status_code != 401 or self.failure is not None:
            return
        try:
            # Outra requisição da mesma consulta pode ter renovado enquanto esta voltava.
            if self._authorization is used:
                self._authorization = await self._connection.renewed(used)
        except Exception as exc:
            self.failure = exc
            return
        self._sign(request)
        response = yield request
        if response.status_code == 401:  # recém-renovado, e ainda assim recusado
            self.failure = AuthorizationRequired()
            await self._connection.refused(self._authorization)

    def _sign(self, request: httpx2.Request) -> None:
        request.headers["Authorization"] = f"Bearer {self._authorization.access_token}"


@dataclass(frozen=True)
class ConnectionView:
    """A conexão de uma empresa, para quem a administra. Sem segredos, exceto o endereço de `authorization_url`."""

    state: ConnectionState
    generation: int = 0
    tools: list[str] = field(default_factory=list)
    error: Failure | None = None
    account_proven: bool = False
    # Só para a sessão que começou a conexão, e só enquanto ela precisa abri-lo.
    authorization_url: str | None = field(default=None, repr=False)


class BlingConnection:
    """A conexão de uma empresa. Nada daqui é compartilhado com outra, exceto a lista de retornos esperados."""

    def __init__(
        self,
        company_id: uuid.UUID,
        settings: BlingSettings,
        store: AuthorizationStore,
        pending: PendingAuthorizations,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
        probe: AccountProbe | None = None,
    ) -> None:
        self.company_id = company_id
        self._settings, self._store, self._pending = settings, store, pending
        self._transport, self._probe = transport, probe
        self._attempt: Attempt | None = None
        self._task: asyncio.Task[None] | None = None
        self._failure: Failure | None = None  # da última tentativa
        self._catalog: tuple[int, list[Tool]] = (0, [])  # lido ao conectar, com a geração a que pertence
        self._client: OAuthClientInformationFull | None = None  # registro que pode ser reaproveitado
        self._account_id: str | None = None  # a última conta provada

    # --- Consultas ----------------------------------------------------------------

    def reading(self) -> "BlingReading":
        return BlingReading(self)

    async def usable(self) -> Authorization:
        authorization = await self._store.load(self.company_id)
        if authorization is None:
            raise AuthorizationInProgress() if self._running() else AuthorizationRequired()
        return authorization

    async def generation(self) -> int | None:
        current = await self._store.load(self.company_id)
        return current.generation if current else None

    async def use[T](
        self,
        authorization: Authorization,
        call: Callable[[Client], Awaitable[T]],
        read_timeout: float | None = None,
    ) -> T:
        if authorization.expired:
            authorization = await self.renewed(authorization)
        bearer = _Bearer(self, authorization)
        try:
            async with self._session(bearer, read_timeout) as client:
                return await call(client)
        except Exception:
            if bearer.failure is not None:
                raise bearer.failure from None
            raise

    @asynccontextmanager
    async def _session(self, auth: httpx2.Auth, read_timeout: float | None = None) -> AsyncIterator[Client]:
        # Mesmos limites de tempo recomendados pelo SDK: 30 s, e 300 s para leitura do stream.
        timeout = httpx2.Timeout(30.0, read=read_timeout or 300.0)
        async with httpx2.AsyncClient(auth=auth, timeout=timeout, transport=self._transport) as http_client:
            transport = streamable_http_client(BLING_MCP_URL, http_client=http_client)
            async with Client(transport, read_timeout_seconds=read_timeout) as client:
                yield client

    # --- Renovação ----------------------------------------------------------------

    async def renewed(self, used: Authorization) -> Authorization:
        try:
            return await self._store.renew(self.company_id, used, self._request_renewal)
        except Superseded:
            raise ConnectionChanged() from None
        except AuthorizationRequired:
            await self.refused(used)
            raise

    async def refused(self, used: Authorization) -> None:
        await self._store.drop(self.company_id, used)

    async def _request_renewal(self, current: Authorization) -> Authorization:
        """Uma tentativa só: repetir um pedido cuja resposta se perdeu poderia invalidar o acesso já trocado."""
        client = OAuthClientInformationFull.model_validate_json(current.client)
        if current.refresh_token is None:
            raise AuthorizationRequired()
        form = {
            "grant_type": "refresh_token",
            "refresh_token": current.refresh_token,
            "client_id": client.client_id,
            "resource": current.resource,
        }
        try:
            async with httpx2.AsyncClient(timeout=RENEWAL_TIMEOUT_SECONDS, transport=self._transport) as http_client:
                response = await http_client.post(current.token_endpoint, data=form)
        except httpx2.HTTPError:
            raise RenewalFailed() from None
        if response.status_code in (400, 401):
            raise AuthorizationRequired()
        if response.status_code != 200:
            raise RenewalFailed(response.status_code)
        try:
            tokens = OAuthToken.model_validate_json(response.content)
        except ValidationError:
            raise RenewalFailed(response.status_code) from None
        return Authorization(
            access_token=tokens.access_token,
            # RFC 6749, seção 6: sem um valor novo, o anterior continua valendo.
            refresh_token=tokens.refresh_token or current.refresh_token,
            client=current.client,
            token_endpoint=current.token_endpoint,
            resource=current.resource,
            scopes=self._granted(tokens) if tokens.scope else current.scopes,
            expires_at=_deadline(tokens),
            account_id=current.account_id,
        )

    # --- Conectar -----------------------------------------------------------------

    def _running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def _still_running(self) -> bool:
        """Uma tentativa só segura a vez enquanto quem a começou ainda puder concluí-la."""
        task, attempt = self._task, self._attempt
        if task is None or task.done() or attempt is None:
            return False
        try:
            await attempt.starter.confirm()
        except ConnectionNotAllowed as exc:
            # `task`, e não `self._task`: durante a espera, outra tentativa pode ter começado, e ela continua.
            await self._stop(task, describe_failure(exc))
        except ConnectionNotConfirmed:
            pass
        return self._running()

    async def _stop(self, task: asyncio.Task[None], failure: Failure | None) -> None:
        if task.done():
            return
        task.cancel()
        await asyncio.wait([task])
        if self._task is task and task.cancelled():
            self._failure = failure

    async def start(self, starter: Starter) -> bool:
        """Começa a conexão em segundo plano. False se já houver uma em andamento nesta empresa."""
        # Depois da espera, outra requisição pode ter começado a dela: por isso a segunda pergunta, sem espera.
        if await self._still_running() or self._running():
            return False
        self._failure = None
        self._catalog = (0, [])  # se a tentativa falhar, o catálogo anterior não é apresentado como atual
        self._attempt = Attempt(starter, self._pending)
        self._task = asyncio.create_task(self._run(self._attempt))
        return True

    async def cancel(self) -> bool:
        """Desiste da tentativa em andamento. Um acesso que já existia continua valendo."""
        task = self._task
        if task is None or task.done():
            return False
        await self._stop(task, None)
        return task.cancelled()

    async def view(self, session_id: uuid.UUID | None = None) -> ConnectionView:
        # Sem conferir quem começou, quem saiu e voltou esperaria uma autorização que já não vale.
        await self._still_running()
        attempt = self._attempt
        if self._running() and attempt is not None:
            own = attempt.starter.session_id == session_id
            return ConnectionView(ConnectionState.RUNNING, authorization_url=attempt.url if own else None)
        current = await self._store.load(self.company_id)
        generation = current.generation if current else 0
        if self._failure is not None:
            return ConnectionView(ConnectionState.FAILED, generation, error=self._failure)
        if current is None:
            return ConnectionView(ConnectionState.IDLE)
        tools = [tool.name for tool in await self.catalog()]
        return ConnectionView(
            ConnectionState.SUCCEEDED, generation, tools, account_proven=current.account_id is not None
        )

    async def catalog(self) -> list[Tool]:
        """Contratos lidos ao conectar, se a autorização daquela leitura ainda for a atual."""
        generation, tools = self._catalog
        current = await self._store.load(self.company_id)
        return tools if current is not None and current.generation == generation else []

    async def _run(self, attempt: Attempt) -> None:
        this = asyncio.current_task()
        assert this is not None  # noqa: S101 (sempre dentro de uma tarefa)
        try:
            authorization, tools = await self._connect(attempt)
        except Exception as exc:
            if this.cancelling():  # o SDK pode trocar o cancelamento por outro erro: desistir não é uma falha
                raise asyncio.CancelledError() from None
            self._failure = failure = describe_failure(exc)
            logger.error("Conexão MCP falhou na etapa %s: %s", failure.stage, failure.message)
        else:
            self._catalog = (authorization.generation, tools)
            logger.info("Conexão MCP concluída: %d ferramentas listadas.", len(tools))
        finally:
            attempt.close()

    async def _connect(self, attempt: Attempt) -> tuple[Authorization, list[Tool]]:
        current = await self._store.load(self.company_id)
        if current is not None:
            try:
                tools = await self.use(current, list_tools)
                await attempt.starter.confirm()
                return current, tools  # o acesso ainda vale: não há por que pedir outro login
            except AuthorizationRequired:
                current = await self._store.load(self.company_id)
        fresh, tools = await self._authorize(attempt)
        if self._account_id is not None and self._account_id != fresh.account_id:
            raise OtherAccount()
        # De novo: a pessoa pode ter saído enquanto o Bling respondia. Até aqui, nada do acesso novo foi guardado.
        await attempt.starter.confirm()
        try:
            stored = await self._store.replace(self.company_id, fresh, current)
        except Superseded:
            raise ConnectionChanged() from None
        self._account_id = stored.account_id
        return stored, tools

    async def _authorize(self, attempt: Attempt) -> tuple[Authorization, list[Tool]]:
        """O login no Bling, em um provedor só desta tentativa: se ela falhar, os tokens somem com ele."""
        reused, self._client = self._client, None  # um registro que falhar não é apresentado de novo
        staged = StagedTokens(reused)
        metadata = _ClientMetadata(
            client_name="Teseu",
            redirect_uris=[self._settings.callback_url],
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            token_endpoint_auth_method="none",  # noqa: S106 (cliente público, sem segredo)
        )
        metadata._accepted = _ACCEPTED[self._settings.scope]

        async def show(authorization_url: str) -> None:
            # Outro pedido na mesma tentativa seria o Bling exigindo mais do que foi aceito.
            if not metadata.scope or attempt.state is not None:
                raise ScopeNotAccepted()
            if not from_bling(provider._get_token_endpoint()):
                raise InvalidAuthorizationUrl()
            await attempt.show(authorization_url)

        provider = OAuthClientProvider(
            server_url=BLING_MCP_URL,
            client_metadata=metadata,
            storage=staged,
            redirect_handler=show,
            callback_handler=attempt.wait,
        )
        async with self._session(provider) as client:
            tools = await list_tools(client)
            account_id = await self._probe(client) if self._probe else None
        if staged.tokens is None or staged.client_info is None:
            raise OAuthFlowError("O servidor não pediu autorização.")
        if staged.client_info.token_endpoint_auth_method not in (None, "none"):
            raise OAuthRegistrationError("Registro com um método de autenticação que não foi pedido.")
        self._client = staged.client_info
        return Authorization(
            access_token=staged.tokens.access_token,
            refresh_token=staged.tokens.refresh_token,
            client=staged.client_info.model_dump_json(exclude_none=True),
            token_endpoint=provider._get_token_endpoint(),
            resource=provider.context.get_resource_url(),
            scopes=self._granted(staged.tokens),
            expires_at=_deadline(staged.tokens),
            account_id=account_id,
        ), tools

    def _granted(self, tokens: OAuthToken) -> frozenset[str]:
        scopes = frozenset((tokens.scope or "").split())
        if not scopes <= _ACCEPTED[self._settings.scope]:
            raise ScopeNotAccepted()  # o Bling deu mais do que foi pedido: aceitar é uma decisão, não um padrão
        return scopes


def _deadline(tokens: OAuthToken) -> datetime | None:
    if tokens.expires_in is None:
        return None
    if tokens.expires_in < 0:
        raise OAuthTokenError("Validade negativa.")
    return datetime.now(UTC) + timedelta(seconds=tokens.expires_in)


class BlingReading:
    """Uma operação de consulta, do começo ao fim na mesma autorização, mesmo que leia várias páginas."""

    def __init__(self, connection: BlingConnection) -> None:
        self._connection = connection
        self._generation: int | None = None

    async def call_read_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        """Executa uma ferramenta de leitura permitida, sem nunca começar um login."""
        if name not in READ_TOOLS:
            raise ValueError("Ferramenta não permitida.")
        authorization = await self._connection.usable()
        if self._generation not in (None, authorization.generation):
            raise ConnectionChanged()
        self._generation = authorization.generation
        result = await self._connection.use(
            authorization, lambda client: client.call_tool(name, arguments), read_timeout=QUERY_TIMEOUT_SECONDS
        )
        # Desconectada, ou ligada a outra conta, enquanto o Bling respondia: o resultado é da anterior.
        if await self._connection.generation() != self._generation:
            raise ConnectionChanged()
        return result

    async def is_current(self) -> bool:
        """False se outra autorização entrou no lugar. Uma que só acabou não invalida o que já foi lido."""
        return self._generation is None or await self._connection.generation() in (None, self._generation)


async def list_tools(client: Client) -> list[Tool]:
    """Lista as ferramentas, sem executá-las."""
    tools: list[Tool] = []
    cursor: str | None = None
    while True:
        result = await client.list_tools(cursor=cursor)
        tools.extend(result.tools)
        cursor = result.next_cursor
        if not cursor:
            return tools


class BlingConnections:
    """As conexões deste processo, por empresa."""

    def __init__(
        self,
        settings: BlingSettings,
        *,
        store: AuthorizationStore | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
        probe: AccountProbe | None = None,
    ) -> None:
        self.settings, self.transport, self.probe = settings, transport, probe
        self.store = store or MemoryAuthorizations()
        self._pending = PendingAuthorizations()
        self._connections: dict[uuid.UUID, BlingConnection] = {}

    def of(self, company_id: uuid.UUID) -> BlingConnection:
        """`company_id` vem de uma sessão conferida, nunca de um valor enviado pelo navegador."""
        if company_id not in self._connections:
            self._connections[company_id] = BlingConnection(
                company_id, self.settings, self.store, self._pending, transport=self.transport, probe=self.probe
            )
        return self._connections[company_id]

    def deliver(self, state: str | None, outcome: AuthorizationCodeResult | Exception) -> Delivery:
        return self._pending.deliver(state, outcome)
