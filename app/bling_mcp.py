"""As conexões com o servidor MCP do Bling, uma por empresa, e a única lista do que pode ser executado nele.

Quem escolhe a empresa é a sessão conferida no servidor (`CompanyUse`, em app/routers/guard.py). Uma empresa
sem conexão não usa a de outra: a resposta é que falta autorizar.
"""

import asyncio
import logging
import uuid
from collections import defaultdict
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol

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

from app.access.context import Identity
from app.access.permissions import AccessDenied
from app.bling_failures import (
    Failure,
    RenewalFailed,
    RevocationFailed,
    describe_failure,
    recall_failure,
)
from app.config import BlingSettings
from app.database.errors import DatabaseError
from app.erp.coverage import sample, tools_of
from app.integrations.catalog import Catalog, ContractChanged, read_catalog
from app.integrations.codes import FailureCode, SecretsUnavailable
from app.integrations.contracts import (
    AccessState,
    AccountMismatch,
    Authorization,
    Call,
    ConnectionState,
    ConnectionStore,
    Health,
    Link,
    RemoteRevocation,
    RenewalUnresolved,
    RenewalUnsent,
    StarterLost,
    Superseded,
)
from app.integrations.resilience import (
    LONGEST_WAIT_SECONDS,
    BlingLimited,
    Lane,
    Pace,
    Patience,
    Refused,
)
from app.mcp_auth import (
    Attempt,
    AuthorizationInProgress,
    AuthorizationRequired,
    ConnectionChanged,
    ConnectionNotAllowed,
    InvalidAuthorizationUrl,
    OtherAccount,
    RenewalLost,
    ScopeNotAccepted,
    StagedTokens,
    Starter,
    from_bling,
)
from app.tool_response import is_not_found

if TYPE_CHECKING:
    from app.erp.rest import RestGateway

logger = logging.getLogger("uvicorn.error")

BLING_MCP_URL = "https://mcp.bling.com.br/mcp"
QUERY_TIMEOUT_SECONDS = 60  # a consulta inteira, com as repetições
_GOODBYE_SECONDS = 2
RENEWAL_TIMEOUT_SECONDS = 30
REVOCATION_TIMEOUT_SECONDS = 10
FOLLOW_SECONDS = 1.0  # de quanto em quanto tempo uma tentativa dá sinal e procura o retorno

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


def accepted_scopes(asked: str) -> frozenset[str]:
    """O que uma conexão pode ter com este `BLING_SCOPE`."""
    return _ACCEPTED[asked]


class _Bearer(httpx2.Auth):
    """Leva o acesso guardado em cada requisição de uma consulta e, se ele for recusado, renova uma vez.

    Não usa o fluxo do SDK, que diante de uma recusa começaria um login: uma consulta nunca abre o navegador.
    """

    def __init__(
        self,
        connection: "BlingConnection",
        authorization: Authorization,
        confirm: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._connection, self._authorization, self._confirm = connection, authorization, confirm
        self.failure: Exception | None = None  # a causa real: o SDK pode embrulhar ou trocar a exceção
        self.refused: Refused | None = None  # a última resposta de erro, com o status que o SDK não conta

    async def async_auth_flow(self, request: httpx2.Request) -> AsyncGenerator[httpx2.Request, httpx2.Response]:
        used = self._authorization
        self._sign(request)
        response = yield request
        self._see(request, response)
        # Depois da primeira falha, as outras requisições da consulta, como a que a encerra, só a repetiriam.
        if response.status_code != 401 or self.failure is not None:
            return
        try:
            # Outra requisição da mesma consulta pode ter renovado enquanto esta voltava.
            if self._authorization is used:
                self._authorization = await self._connection.renewed(used)
            # A requisição recusada vai sair de novo, e a renovação pode ter demorado.
            if self._confirm is not None:
                await self._confirm()
        except Exception as exc:
            self.failure = exc
            return
        self._sign(request)
        response = yield request
        self._see(request, response)
        if response.status_code == 401:  # recém-renovado, e ainda assim recusado
            self.failure = AuthorizationRequired()
            await self._connection.refused(self._authorization)

    def _see(self, request: httpx2.Request, response: httpx2.Response) -> None:
        # Abrir e encerrar a sessão podem ser recusados sem que a consulta falhe.
        if request.method == "POST" and response.status_code >= 400:
            self.refused = Refused.read(response)

    def _sign(self, request: httpx2.Request) -> None:
        request.headers["Authorization"] = f"Bearer {self._authorization.access_token}"


@dataclass(frozen=True)
class ConnectionView:
    """O que se pode mostrar de uma conexão, sem segredos."""

    state: ConnectionState
    access: AccessState = AccessState.NONE
    generation: int = 0
    tools: list[str] = field(default_factory=list)
    error: Failure | None = None
    account_proven: bool = False
    connected_at: datetime | None = None
    ended_at: datetime | None = None
    scopes: frozenset[str] = frozenset()  # os que vieram com o acesso em uso; vazio se não houver um
    health: Health = field(default_factory=Health)
    remote_revocation: RemoteRevocation | None = None
    # Só para a sessão que começou a conexão, e só enquanto ela precisa abri-lo.
    authorization_url: str | None = field(default=None, repr=False)


@dataclass
class _Local:
    """O que este processo sabe a mais sobre uma empresa. Pode sumir sem que a conexão se perca."""

    task: asyncio.Task[None] | None = None
    attempt: Attempt | None = None
    catalog: tuple[int, list[Tool]] = (0, [])  # lido ao conectar, com a geração a que pertence


class BlingConnection:
    """A conexão de uma empresa, do ponto de vista de uma pessoa dela. Nada daqui é compartilhado com outra."""

    def __init__(self, hub: "BlingConnections", who: Identity, local: _Local) -> None:
        self.who, self._hub, self._local = who, hub, local
        self._store = hub.store

    # --- Consultas ----------------------------------------------------------------

    def reading(
        self, allowed: Callable[[], Awaitable[bool]] | None = None, generation: int | None = None
    ) -> "BlingReading":
        """`allowed` diz se quem pediu ainda pode. É perguntado de novo imediatamente antes de cada consulta.

        Com `generation`, só uma autorização dela serve: nada é consultado com outra.
        """
        return BlingReading(self, allowed, generation)

    async def usable(self) -> Authorization:
        authorization = await self._store.load(self.who)
        if authorization is None:
            raise AuthorizationInProgress() if self.running else AuthorizationRequired()
        return authorization

    @property
    def pace(self) -> Pace:
        return self._hub.pace

    @property
    def more(self) -> dict[str, dict[str, Any]]:
        return self._hub.more

    @property
    def rest(self) -> "RestGateway | None":
        return self._hub.rest

    async def wait_turn(self, left: Callable[[], float]) -> bool:
        """Espera a vez, e diz se esperou. O Bling pode pedir uma pausa a outro enquanto isso: a vez então é outra."""
        waited = False
        while True:
            turn = await self._store.turn(self.who, Lane.COMMON)
            if not turn.granted or turn.seconds >= left():
                raise BlingLimited(turn.seconds)
            if turn.seconds <= 0:
                return waited
            await self.pace.sleep(turn.seconds)
            waited = True
            if await self._store.pause(self.who) <= 0:
                return waited

    async def hold(self, generation: int, seconds: float) -> None:
        with suppress(DatabaseError):  # a pausa protege as outras consultas; esta já tem o que responder
            await self._store.hold(self.who, generation, seconds)

    async def note(self, call: Call) -> None:
        """Anotar é secundário: se o banco oscilar, a consulta que deu certo continua valendo."""
        try:
            await self._store.note(self.who, call)
        except (AccessDenied, DatabaseError):
            logger.warning("Não foi possível anotar a última comunicação com o Bling.")

    async def generation(self) -> int:
        link = await self._store.link(self.who)
        return link.generation if link else 0

    async def use[T](
        self,
        authorization: Authorization,
        call: Callable[[Client], Awaitable[T]],
        read_timeout: float | None = None,
        confirm: Callable[[], Awaitable[None]] | None = None,
    ) -> T:
        if authorization.expired:
            authorization = await self.renewed(authorization)
        bearer = _Bearer(self, authorization, confirm)
        try:
            async with self._session(bearer, read_timeout) as client:
                return await call(client)
        except Exception:
            cause = bearer.failure or (bearer.refused and bearer.refused.error())
            if cause is not None:
                raise cause from None
            raise

    @asynccontextmanager
    async def _session(self, auth: httpx2.Auth, read_timeout: float | None = None) -> AsyncIterator[Client]:
        # Mesmos limites de tempo recomendados pelo SDK: 30 s, e 300 s para leitura do stream.
        timeout = httpx2.Timeout(30.0, read=read_timeout or 300.0)
        async with httpx2.AsyncClient(auth=auth, timeout=timeout, transport=self._hub.transport) as http_client:
            transport = streamable_http_client(BLING_MCP_URL, http_client=http_client)
            async with Client(transport, read_timeout_seconds=read_timeout) as client:
                yield client

    # --- Renovação ----------------------------------------------------------------

    async def renewed(self, used: Authorization) -> Authorization:
        try:
            return await self._store.renew(self.who, used, self._request_renewal, self._discard)
        except Superseded:
            raise ConnectionChanged() from None
        except (RenewalUnresolved, RenewalUnsent):
            raise RenewalFailed() from None

    async def refused(self, used: Authorization) -> None:
        await self._store.refuse(self.who, used)

    async def _request_renewal(self, current: Authorization) -> Authorization:
        """Uma tentativa só. Só uma conexão que não abriu prova que o código não saiu daqui; o resto é dúvida."""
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
            async with asyncio.timeout(RENEWAL_TIMEOUT_SECONDS):
                # Abrir a conexão tem o próprio prazo: se estourar ali, ainda se sabe que nada foi enviado.
                limits = httpx2.Timeout(None, connect=RENEWAL_TIMEOUT_SECONDS / 2)
                async with httpx2.AsyncClient(timeout=limits, transport=self._hub.transport) as http_client:
                    response = await http_client.post(current.token_endpoint, data=form)
        except (httpx2.ConnectError, httpx2.ConnectTimeout):
            raise RenewalUnsent() from None
        except (httpx2.HTTPError, TimeoutError):
            raise RenewalLost() from None
        if response.status_code in (400, 401):
            raise AuthorizationRequired()
        if response.status_code != 200:
            raise RenewalLost()
        try:
            tokens = OAuthToken.model_validate_json(response.content)
        except ValidationError:
            raise RenewalLost() from None
        return Authorization(
            access_token=tokens.access_token,
            # RFC 6749, seção 6: sem um valor novo, o anterior continua valendo.
            refresh_token=tokens.refresh_token or current.refresh_token,
            client=current.client,
            token_endpoint=current.token_endpoint,
            revocation_endpoint=current.revocation_endpoint,
            resource=current.resource,
            scopes=self._granted(tokens) if tokens.scope else current.scopes,
            expires_at=_deadline(tokens),
            account_id=current.account_id,
        )

    # --- Desconectar --------------------------------------------------------------

    async def disconnect(self) -> RemoteRevocation | None:
        """Desliga aqui na hora e tenta desligar também no Bling. None se não havia uma conexão."""
        withdrawn = await self._store.withdraw(self.who)
        if withdrawn is None:
            return None
        await self._stop()
        self._local.catalog = (0, [])
        try:
            await self._revoke(withdrawn.authorization)
            if await self._store.settle(withdrawn):
                return RemoteRevocation.DONE
        except (RevocationFailed, DatabaseError):
            pass
        logger.warning("Conexão com o Bling desligada aqui, sem confirmação do Bling")
        return RemoteRevocation.PENDING

    async def _discard(self, fresh: Authorization) -> bool:
        """O acesso que chegou depois de a conexão mudar: ninguém o guarda, e ele não pode ficar valendo no Bling."""
        try:
            await self._revoke(fresh)
        except RevocationFailed:
            logger.warning("Um acesso novo do Bling foi descartado, sem confirmação de que foi desligado lá")
            return False
        return True

    async def _revoke(self, authorization: Authorization | None) -> None:
        """RFC 7009: revogar o código de renovação encerra também os acessos que saíram dele."""
        if authorization is None or authorization.revocation_endpoint is None:
            raise RevocationFailed()
        client = OAuthClientInformationFull.model_validate_json(authorization.client)
        refresh = authorization.refresh_token
        form = {
            "token": refresh or authorization.access_token,
            "token_type_hint": "refresh_token" if refresh else "access_token",
            "client_id": client.client_id,
        }
        try:
            async with asyncio.timeout(REVOCATION_TIMEOUT_SECONDS):
                async with httpx2.AsyncClient(timeout=None, transport=self._hub.transport) as http_client:  # noqa: S113
                    response = await http_client.post(authorization.revocation_endpoint, data=form)
        except (httpx2.HTTPError, TimeoutError):
            raise RevocationFailed() from None
        if response.status_code != 200:
            raise RevocationFailed()

    # --- Conectar -----------------------------------------------------------------

    @property
    def running(self) -> bool:
        """Se este processo conduz uma tentativa. Quem sabe de todos é o banco."""
        return self._local.task is not None and not self._local.task.done()

    async def start(self, starter: Starter) -> bool:
        """Começa a conexão em segundo plano. False se já houver uma em andamento nesta empresa."""
        attempt = Attempt(starter, lambda state, url: self._store.show(self.who, attempt.id, state, url))
        if not await self._store.begin(self.who, starter.mark, attempt.id):
            return False
        await self._stop()  # a anterior deste processo já não vale: o banco deu a vez a esta
        self._local.catalog = (0, [])  # se a tentativa falhar, o catálogo anterior não é apresentado como atual
        self._local.attempt = attempt
        self._local.task = asyncio.create_task(self._run(attempt))
        return True

    async def cancel(self) -> bool:
        """Desiste da tentativa em andamento, em qualquer processo. Um acesso que já existia continua valendo."""
        ended = await self._store.cancel(self.who)
        if ended:
            await self._stop()
        return ended

    async def _stop(self) -> None:
        task = self._local.task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.wait([task])

    async def view(self, session_id: uuid.UUID | None = None) -> ConnectionView:
        link, attempt = await self._store.link(self.who), await self._store.attempt(self.who, session_id)
        access = await self._access_state(link)
        generation = link.generation if link else 0
        active = link is not None and link.active
        health = await self._store.health(self.who)
        failed = attempt.failure is not None and (link is None or attempt.ended_at > link.changed_at)
        state, error = ConnectionState.IDLE, None
        if attempt.running:
            state = ConnectionState.RUNNING
        elif failed:
            state, error = ConnectionState.FAILED, recall_failure(attempt.failure)
        elif access is AccessState.UNAVAILABLE:
            state, error = ConnectionState.FAILED, describe_failure(SecretsUnavailable())
        elif access in (AccessState.VALID, AccessState.EXPIRED, AccessState.RENEWING):
            state = ConnectionState.SUCCEEDED
        return ConnectionView(
            state,
            access,
            generation,
            list(health.tools) if state is ConnectionState.SUCCEEDED else [],
            error,
            account_proven=active and link.account_id is not None,
            connected_at=link.connected_at if link else None,
            ended_at=link.changed_at if link and not active else None,
            scopes=link.scopes if active else frozenset(),
            health=health,
            remote_revocation=link.remote_revocation if link else None,
            authorization_url=attempt.url,
        )

    async def _access_state(self, link: Link | None) -> AccessState:
        if link is None:
            return AccessState.NONE
        if link.remote_revocation is not None:
            return AccessState.DISCONNECTED
        try:
            current = await self._store.load(self.who)
        except SecretsUnavailable:
            return AccessState.UNAVAILABLE
        if current is None:
            return AccessState.RECONNECT
        if link.renewing:
            return AccessState.RENEWING
        return AccessState.EXPIRED if current.expired else AccessState.VALID

    async def catalog(self) -> list[Tool]:
        """Contratos lidos ao conectar, neste processo, se a autorização daquela leitura ainda for a atual."""
        known, tools = self._local.catalog
        link = await self._store.link(self.who)
        return tools if link is not None and link.active and link.generation == known else []

    async def _run(self, attempt: Attempt) -> None:
        this = asyncio.current_task()
        assert this is not None  # noqa: S101 (sempre dentro de uma tarefa)
        attempt.watch = asyncio.create_task(self._follow(attempt, this))
        failure: FailureCode | None = None
        try:
            generation, tools = await self._connect(attempt)
        except BaseException as exc:
            # O SDK pode trocar o cancelamento por outro erro: desistir não é uma falha.
            if this.cancelling() or not isinstance(exc, Exception):
                failure = FailureCode.INTERRUPTED  # sem efeito se a tentativa já tiver sido encerrada por alguém
                raise asyncio.CancelledError() from None
            found = describe_failure(exc)
            failure = found.code
            logger.error("Conexão MCP falhou na etapa %s: %s", found.stage, found.message)
        else:
            self._local.catalog = (generation, tools)
            await self.note(Call(generation, None, 0, 1, catalog=read_catalog(tools, self.more)))
            logger.info("Conexão MCP concluída: %d ferramentas listadas.", len(tools))
        finally:
            attempt.watch.cancel()
            if failure is not None:
                with suppress(DatabaseError):  # sem banco, a tentativa acaba sozinha por falta de sinal
                    await self._store.end(attempt.id, failure)

    async def _follow(self, attempt: Attempt, task: asyncio.Task[None]) -> None:
        """Mostra aos outros processos que esta tentativa está de pé e traz o que eles receberam."""
        while True:
            attempt.woken.clear()
            try:
                signal = await self._store.follow(self.who, attempt.id)
            except SecretsUnavailable as exc:
                attempt.settle(exc)
            except DatabaseError:
                pass  # uma oscilação não derruba quem está autorizando; a conclusão confere tudo de novo
            else:
                if not signal.alive:
                    task.cancel()
                    return
                if signal.answer is not None:
                    attempt.settle(signal.answer)
            with suppress(TimeoutError):
                await asyncio.wait_for(attempt.woken.wait(), FOLLOW_SECONDS)

    async def _connect(self, attempt: Attempt) -> tuple[int, list[Tool]]:
        try:
            current = await self._store.load(self.who)
        except SecretsUnavailable:
            current = None  # a chave daquele acesso se perdeu: conectar de novo é a saída
        if current is not None:
            try:
                tools = await self.use(current, list_tools)
                await attempt.starter.confirm()
                await attempt.stop_watching()
                await self._store.end(attempt.id)
                return current.generation, tools  # o acesso ainda vale: não há por que pedir outro login
            except AuthorizationRequired:
                pass
        fresh, tools = await self._authorize(attempt)
        # De novo: a pessoa pode ter saído enquanto o Bling respondia. Até aqui, nada do acesso novo foi guardado.
        await attempt.starter.confirm()
        await attempt.stop_watching()  # daqui em diante quem encerra a tentativa é a própria gravação
        try:
            stored = await self._store.save(self.who, attempt.id, fresh)
        except Superseded:
            raise ConnectionChanged() from None
        except StarterLost:
            raise ConnectionNotAllowed() from None
        except AccountMismatch:
            raise OtherAccount() from None
        return stored.generation, tools

    async def _authorize(self, attempt: Attempt) -> tuple[Authorization, list[Tool]]:
        """O login no Bling, em um provedor só desta tentativa: se ela falhar, os tokens somem com ele."""
        staged = StagedTokens()  # um registro novo a cada vez: o de antes pode ter sido de outra conta
        metadata = _ClientMetadata(
            client_name="Teseu",
            redirect_uris=[self._hub.settings.callback_url],
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            token_endpoint_auth_method="none",  # noqa: S106 (cliente público, sem segredo)
        )
        metadata._accepted = _ACCEPTED[self._hub.settings.scope]

        async def show(authorization_url: str) -> None:
            # Outro pedido na mesma tentativa seria o Bling exigindo mais do que foi aceito.
            if not metadata.scope or attempt.shown:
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
            account_id = await self._hub.probe(client) if self._hub.probe else None
        if staged.tokens is None or staged.client_info is None:
            raise OAuthFlowError("O servidor não pediu autorização.")
        if staged.client_info.token_endpoint_auth_method not in (None, "none"):
            raise OAuthRegistrationError("Registro com um método de autenticação que não foi pedido.")
        return Authorization(
            access_token=staged.tokens.access_token,
            refresh_token=staged.tokens.refresh_token,
            client=staged.client_info.model_dump_json(exclude_none=True),
            token_endpoint=provider._get_token_endpoint(),
            revocation_endpoint=_revocation_endpoint(provider),
            resource=provider.context.get_resource_url(),
            scopes=self._granted(staged.tokens),
            expires_at=_deadline(staged.tokens),
            account_id=account_id,
        ), tools

    def _granted(self, tokens: OAuthToken) -> frozenset[str]:
        scopes = frozenset((tokens.scope or "").split())
        if not scopes <= _ACCEPTED[self._hub.settings.scope]:
            raise ScopeNotAccepted()  # o Bling deu mais do que foi pedido: aceitar é uma decisão, não um padrão
        return scopes


def _revocation_endpoint(provider: OAuthClientProvider) -> str | None:
    """Onde desligar o acesso, se o servidor publicar um endereço para isso. Leva um segredo: só ao Bling."""
    metadata = provider.context.oauth_metadata
    url = str(metadata.revocation_endpoint) if metadata and metadata.revocation_endpoint else None
    return url if url and from_bling(url) else None


def _deadline(tokens: OAuthToken) -> datetime | None:
    if tokens.expires_in is None:
        return None
    if tokens.expires_in < 0:
        raise OAuthTokenError("Validade negativa.")
    return datetime.now(UTC) + timedelta(seconds=tokens.expires_in)


# Falhas daqui, e não da comunicação: não dizem nada sobre o Bling.
_NOT_COMMUNICATION = (
    AccessDenied,
    DatabaseError,
    SecretsUnavailable,
    AuthorizationInProgress,
    AuthorizationRequired,
    ConnectionChanged,
)


class _KeptSession:
    """Uma sessão do MCP aberta entre as chamadas de uma mesma operação. Um total de dez páginas se apresenta uma vez.

    Ela vive em uma tarefa própria: uma falha dela em segundo plano aparece na próxima chamada, com a causa certa, em
    vez de interromper o que estiver acontecendo entre duas páginas.
    """

    def __init__(
        self, connection: BlingConnection, authorization: Authorization, confirm: Callable[[], Awaitable[None]]
    ) -> None:
        self.authorization = authorization
        self.catalog: Catalog | None = None
        self._calls: asyncio.Queue[tuple[Callable[[Client], Awaitable[Any]], asyncio.Future] | None] = asyncio.Queue()
        self._task = asyncio.create_task(connection.use(authorization, self._serve, QUERY_TIMEOUT_SECONDS, confirm))

    @property
    def over(self) -> bool:
        return self._task.done()

    async def _serve(self, client: Client) -> None:
        while (asked := await self._calls.get()) is not None:
            call, answer = asked
            result = await call(client)
            if not answer.done():
                answer.set_result(result)

    async def ask[T](self, call: Callable[[Client], Awaitable[T]]) -> T:
        answer: asyncio.Future[T] = asyncio.get_running_loop().create_future()
        self._calls.put_nowait((call, answer))
        await asyncio.wait({answer, self._task}, return_when=asyncio.FIRST_COMPLETED)
        if not answer.done():
            answer.cancel()
            self._task.result()  # termina sempre com a falha: sem ela, a sessão só acaba depois de responder
        return answer.result()

    async def close(self, *, now: bool) -> None:
        """`now` quando algo falhou. Sem falha, ela se despede do Bling, mas ninguém espera muito por isso."""
        self._calls.put_nowait(None)
        if not now:
            await asyncio.wait({self._task}, timeout=_GOODBYE_SECONDS)
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)


class BlingReading:
    """Uma operação de consulta, do começo ao fim na mesma autorização, mesmo que leia várias páginas."""

    def __init__(
        self,
        connection: BlingConnection,
        allowed: Callable[[], Awaitable[bool]] | None = None,
        generation: int | None = None,
    ) -> None:
        self._connection, self._allowed = connection, allowed
        self._generation = generation
        self._conditions: list[Callable[[], Awaitable[None]]] = []
        self._refusal: Exception | None = None  # a causa real: o SDK embrulha o que é levantado dentro da sessão dele
        self._patience = Patience(connection.pace)
        self._keeping = False
        self._session: _KeptSession | None = None

    @asynccontextmanager
    async def kept_open(self) -> AsyncIterator[None]:
        """Reaproveita a sessão do MCP até o fim do bloco. Vez, permissão e geração são conferidas a cada chamada."""
        self._keeping = True
        try:
            yield
        finally:
            self._keeping = False
            await self._drop(now=False)

    @contextmanager
    def only_while(self, condition: Callable[[], Awaitable[None]]) -> Iterator[None]:
        """Mais uma conferência antes de cada consulta do bloco. Ela recusa com uma exceção, que chega a quem pediu.

        Serve ao que é mais estreito do que a permissão: quem perde uma unidade e mantém outra continua podendo ver
        estoque, mas não o daquela.
        """
        self._conditions.append(condition)
        try:
            yield
        finally:
            self._conditions.remove(condition)

    async def _confirm(self) -> None:
        """Imediatamente antes de uma consulta sair. O que já saiu não volta; o que se garante é não sair outra."""
        try:
            if self._allowed is not None and not await self._allowed():
                raise AccessDenied()
            if await self._connection.generation() != self._generation:
                raise ConnectionChanged()
            for condition in self._conditions:
                await condition()
        except Exception as exc:
            self._refusal = exc
            raise

    async def _drop(self, *, now: bool) -> None:
        session, self._session = self._session, None
        if session is not None:
            await session.close(now=now)

    async def _use[T](self, authorization: Authorization, call: Callable[[Client], Awaitable[T]]) -> T:
        self._refusal = None
        try:
            return await self._send(authorization, call)
        except Exception:
            if self._refusal is not None:
                raise self._refusal from None
            raise

    async def _send[T](self, authorization: Authorization, call: Callable[[Client], Awaitable[T]]) -> T:
        if not self._keeping:
            return await self._connection.use(
                authorization, call, read_timeout=QUERY_TIMEOUT_SECONDS, confirm=self._confirm
            )
        # Um acesso renovado abre outra: a sessão nunca sobrevive à autorização que a abriu.
        if self._session is not None and (self._session.over or self._session.authorization != authorization):
            await self._drop(now=False)
        if self._session is None:
            self._session = _KeptSession(self._connection, authorization, self._confirm)
        try:
            return await self._session.ask(call)
        except BaseException:
            await self._drop(now=True)
            raise

    async def call_read_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        """Executa uma ferramenta de leitura permitida, sem nunca começar um login."""
        if name not in READ_TOOLS and name not in self.tools:
            raise ValueError("Ferramenta não permitida.")

        async def call(client: Client, catalog: Catalog) -> CallToolResult:
            if not catalog.accepts(name, arguments):
                raise ContractChanged()
            try:
                return await client.call_tool(name, arguments)
            except RuntimeError:  # o SDK conferiu a resposta com o contrato, e ela não o segue
                raise ContractChanged() from None

        return await self._perform(call)

    @property
    def tools(self) -> frozenset[str]:
        """O que pode ser chamado nesta instalação."""
        return READ_TOOLS | self._connection.more.keys()

    @property
    def has_rest(self) -> bool:
        return self._connection.rest is not None

    async def call_rest(self, path: str, arguments: dict[str, Any]) -> Any:
        """Uma leitura que só a REST faz, com a mesma vez, as mesmas conferências e a mesma geração da conexão.

        O limite do Bling é da conta, e não do conector: as duas saem da mesma fila.
        """
        rest = self._connection.rest
        if rest is None:
            raise ValueError("Operação não permitida.")

        async def send() -> Any:
            self._refusal = None
            await self._confirm()
            return await rest.get(self._connection.who, path, arguments)

        return await self._perform(send=send)

    async def verify(self) -> None:
        """Confirma que o Bling responde e lê os contratos de novo, sem consultar nenhum dado da empresa."""

        async def nothing(_: Client, __: Catalog) -> None: ...

        await self._perform(nothing)

    async def _perform[T](
        self,
        call: Callable[[Client, Catalog], Awaitable[T]] | None = None,
        send: Callable[[], Awaitable[T]] | None = None,
    ) -> T:
        """Espera a vez, consulta e, em uma falha passageira, repete dentro do mesmo prazo.

        O prazo é da consulta inteira, com esperas e repetições: insistir nunca a deixa mais longa do que uma que
        travou. Cancelar funciona em qualquer ponto, e o que já foi reservado só deixa um horário vazio.
        """
        pace = self._connection.pace
        started, attempt, limited, asked = pace.clock(), 0, False, False
        catalog: Catalog | None = None

        async def checked(client: Client) -> T:
            nonlocal catalog
            kept = self._session
            # O SDK leria o catálogo de qualquer jeito, para conferir a resposta. Antes, serve também ao pedido.
            catalog = (kept and kept.catalog) or read_catalog(await list_tools(client), self._connection.more)
            if kept:
                kept.catalog = catalog
            # Abrir a sessão, ler o catálogo e as páginas anteriores também são esperas (D6-09).
            await self._confirm()
            return await call(client, catalog)

        def left() -> float:
            return QUERY_TIMEOUT_SECONDS - (pace.clock() - started)

        def note(failure: FailureCode | None) -> Awaitable[None]:
            taken = pace.clock() - started
            return self._connection.note(Call(self._generation, failure, taken, attempt, limited, catalog))

        while True:
            authorization = await self._current()
            asked = False
            try:
                if await self._connection.wait_turn(left) or attempt:
                    # Durante a espera a pessoa pode ter saído, e a empresa, desconectado. É conferido de novo antes da
                    # consulta; aqui, evita até a abertura de uma sessão com o acesso de antes.
                    if self._allowed is not None and not await self._allowed():
                        raise AccessDenied()
                    authorization = await self._current()
                attempt, asked = attempt + 1, True
                async with asyncio.timeout(max(left(), 0)):
                    result = await (send() if send else self._use(authorization, checked))
            except RenewalLost:
                await note(FailureCode.RENEWAL_LOST)
                raise
            except _NOT_COMMUNICATION:
                raise
            except Exception as exc:
                if exc is self._refusal:  # uma condição de quem pediu, e não uma falha da comunicação
                    raise
                again = self._patience.wait(exc, attempt, left()) if attempt else None
                if isinstance(exc, BlingLimited) and asked:  # foi o Bling que pediu, e não a fila daqui
                    limited = True
                    await self._connection.hold(self._generation, exc.seconds or again or LONGEST_WAIT_SECONDS)
                if again is None:
                    await note(describe_failure(exc).code)
                    raise
                await pace.sleep(again)
            else:
                break
        failed = isinstance(result, CallToolResult) and result.is_error and not is_not_found(result)
        await note(FailureCode.TOOL if failed else None)
        # Desconectada, ou ligada a outra conta, enquanto o Bling respondia: o resultado é da anterior.
        if await self._connection.generation() != self._generation:
            raise ConnectionChanged()
        return result

    @property
    def generation(self) -> int | None:
        """A pedida ou a da primeira chamada; nenhuma outra é aceita depois. None antes dela."""
        return self._generation

    async def _current(self) -> Authorization:
        authorization = await self._connection.usable()
        if self._generation not in (None, authorization.generation):
            raise ConnectionChanged()
        self._generation = authorization.generation
        return authorization

    async def is_current(self) -> bool:
        """False se a empresa desconectou ou outra autorização entrou no lugar.

        Uma que o Bling só deixou de aceitar não invalida o que já foi lido com ela.
        """
        return self._generation is None or await self._connection.generation() == self._generation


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
    """As conexões de todas as empresas, vistas deste processo."""

    def __init__(
        self,
        settings: BlingSettings,
        store: ConnectionStore,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
        probe: AccountProbe | None = None,
        pace: Pace | None = None,
        rest: "RestGateway | None" = None,
    ) -> None:
        # O que esta instalação ligou além de READ_TOOLS, e nunca uma ferramenta que não seja de leitura.
        self.more = {name: sample(name) for name in tools_of(settings.reads) - READ_TOOLS}
        self.rest = rest
        self.pace = pace or Pace()
        self.settings, self.store, self.transport, self.probe = settings, store, transport, probe
        self._local: defaultdict[uuid.UUID, _Local] = defaultdict(_Local)

    def of(self, who: Identity) -> BlingConnection:
        """`who` vem de uma sessão conferida, nunca de um valor enviado pelo navegador."""
        return BlingConnection(self, who, self._local[who.company_id])

    async def deliver(self, state: str | None, outcome: AuthorizationCodeResult | Exception) -> bool:
        """Entrega o retorno uma única vez, e só à tentativa cujo state confere, mesmo que outro processo a conduza."""
        attempt_id = await self.store.answer(state, outcome) if state else None
        for local in self._local.values():
            if local.attempt is not None and local.attempt.id == attempt_id:
                local.attempt.woken.set()
        return attempt_id is not None

    async def close(self) -> None:
        """Ao parar: encerra as tentativas daqui, para a pessoa saber que precisa recomeçar."""
        stopped = [local for local in self._local.values() if local.task is not None and not local.task.done()]
        for local in stopped:
            local.task.cancel()
        await asyncio.gather(*(local.task for local in stopped), return_exceptions=True)
        for local in stopped:
            with suppress(DatabaseError):  # uma tarefa cancelada antes de começar não chegou a contar que acabou
                await self.store.end(local.attempt.id, FailureCode.INTERRUPTED)
        await self.store.close()
