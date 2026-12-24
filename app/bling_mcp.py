import asyncio
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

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
from mcp.shared.auth import OAuthClientMetadata
from mcp.shared.exceptions import MCPError
from mcp_types import REQUEST_TIMEOUT, CallToolResult, Tool

from app.database.errors import DatabaseError
from app.mcp_auth import (
    AuthorizationDenied,
    AuthorizationInProgress,
    AuthorizationRequired,
    AuthorizationTimeout,
    BrowserUnavailable,
    ConnectionNotAllowed,
    ConnectionNotConfirmed,
    InMemoryTokenStorage,
    InvalidAuthorizationUrl,
    redirect_to_authorization,
    wait_for_authorization,
)

logger = logging.getLogger("uvicorn.error")

BLING_MCP_URL = "https://mcp.bling.com.br/mcp"
REDIRECT_URI = "http://127.0.0.1:8000/auth/bling/callback"
QUERY_TIMEOUT_SECONDS = 60

# Únicas ferramentas que a aplicação pode executar. O token também permite escrita,
# então este controle é o que restringe a aplicação a consultas.
READ_TOOLS = frozenset(
    {
        "listSalesOrders",
        "getSalesOrder",
        "listStatusModules",
        "listStatusModuleTransitions",
    }
)

# Armazenamento em memória: perde tokens e registro do cliente ao encerrar o processo.
_storage = InMemoryTokenStorage()

# Usado só nos testes para trocar a rede por um transporte simulado.
_http_transport: httpx2.AsyncBaseTransport | None = None


def _client_metadata() -> OAuthClientMetadata:
    # O escopo é escolhido pelo SDK a partir da descoberta do servidor.
    return OAuthClientMetadata(
        client_name="Bling AI (local)",
        redirect_uris=[REDIRECT_URI],
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        token_endpoint_auth_method="none",  # noqa: S106 (cliente público, sem segredo)
    )


@dataclass
class _AuthorizationMode:
    interactive: bool
    required: bool = False
    provider: OAuthClientProvider | None = None  # o que esta operação está usando
    allowed: "StillAllowed | None" = None  # só na conexão: quem a começou ainda pode?
    authorized: bool = False  # esta operação recebeu uma autorização nova

    async def confirm(self) -> None:
        """Na dúvida, não: sem o banco, ninguém garante que a pessoa ainda pode."""
        if self.allowed is None:
            raise ConnectionNotAllowed()
        try:
            allowed = await self.allowed()
        except DatabaseError:
            raise ConnectionNotConfirmed() from None
        if not allowed:
            raise ConnectionNotAllowed()


# Pergunta ao banco se a sessão que começou a conexão ainda vale, com a mesma pessoa, empresa e perfil.
# O retorno do Bling chega em outro endereço, sem o cookie, e não diz quem é.
StillAllowed = Callable[[], Awaitable[bool]]


# Modo da operação atual. Só a conexão explícita pode abrir o navegador.
_mode: ContextVar[_AuthorizationMode] = ContextVar("bling_authorization_mode")

_provider: OAuthClientProvider | None = None


async def _on_authorization_needed(authorization_url: str) -> None:
    mode = _mode.get()
    if not mode.interactive:
        mode.required = True
        # Uma consulta antiga pode ser recusada durante ou depois de uma nova conexão; ela não a desfaz.
        if mode.provider is _provider and not _connecting():
            _discard_authorization()
        raise AuthorizationRequired()
    await redirect_to_authorization(authorization_url)


async def _wait_for_owner() -> AuthorizationCodeResult:
    """Antes de trocar o código do retorno por um acesso ao Bling."""
    result = await wait_for_authorization()
    mode = _mode.get()
    await mode.confirm()
    mode.authorized = True
    return result


def _discard_authorization() -> None:
    """O Bling não aceita mais este acesso: nada dele pode parecer válido.

    O provedor guarda uma cópia dos tokens; mantê-lo faria a reconexão usar essa cópia. O
    armazenamento é trocado, e não esvaziado, para que uma renovação ainda em andamento no
    provedor antigo não grave seus tokens na conexão seguinte.
    """
    global _provider, _storage, _status, _catalog
    client_info = _storage.client_info
    _storage = InMemoryTokenStorage()
    _storage.client_info = client_info  # o registro do cliente continua válido
    _provider = None
    _status = ConnectionStatus()
    _catalog = []


def _get_provider() -> OAuthClientProvider:
    """Reutiliza o provedor: é nele que o SDK guarda a validade usada para renovar o token."""
    global _provider
    if _provider is None:
        _provider = OAuthClientProvider(
            server_url=BLING_MCP_URL,
            client_metadata=_client_metadata(),
            storage=_storage,
            redirect_handler=_on_authorization_needed,
            callback_handler=_wait_for_owner,
        )
    return _provider


@asynccontextmanager
async def _open_session(mode: _AuthorizationMode, read_timeout: float | None = None) -> AsyncIterator[Client]:
    mode.provider = _get_provider()
    token = _mode.set(mode)
    try:
        # Mesmos limites de tempo recomendados pelo SDK: 30 s, e 300 s para leitura do stream.
        timeout = httpx2.Timeout(30.0, read=read_timeout or 300.0)
        async with httpx2.AsyncClient(auth=mode.provider, timeout=timeout, transport=_http_transport) as http_client:
            transport = streamable_http_client(BLING_MCP_URL, http_client=http_client)
            async with Client(transport, read_timeout_seconds=read_timeout) as client:
                yield client
    finally:
        _mode.reset(token)


async def list_tools(mode: _AuthorizationMode) -> list[Tool]:
    """Autoriza (se necessário), inicializa a sessão MCP e lista as ferramentas, sem executá-las."""
    tools: list[Tool] = []
    async with _open_session(mode) as client:
        cursor: str | None = None
        while True:
            result = await client.list_tools(cursor=cursor)
            tools.extend(result.tools)
            cursor = result.next_cursor
            if not cursor:
                break
    return tools


async def call_read_tool(name: str, arguments: dict[str, Any]) -> CallToolResult:
    """Executa uma ferramenta de leitura permitida, sem nunca abrir o navegador."""
    if name not in READ_TOOLS:
        raise ValueError("Ferramenta não permitida.")
    if _connecting():
        raise AuthorizationInProgress()
    if await _storage.get_tokens() is None:
        raise AuthorizationRequired()

    mode = _AuthorizationMode(interactive=False)
    try:
        async with _open_session(mode, read_timeout=QUERY_TIMEOUT_SECONDS) as client:
            return await client.call_tool(name, arguments)
    except Exception:
        # O SDK pode embrulhar ou trocar a exceção; o modo registra a causa real.
        if mode.required:
            raise AuthorizationRequired() from None
        raise


# --- Diagnóstico com mensagens controladas -----------------------------------------
#
# O texto das exceções do SDK pode conter corpo de resposta, state ou URLs. O status e
# os logs da aplicação mostram só a etapa e uma mensagem fixa escolhida pelo tipo do
# erro; números de status HTTP são os únicos valores extraídos.

_HTTP_STATUS = re.compile(r"^(?:Token exchange failed \(|Token refresh failed: |Registration failed: )(\d{3})")


@dataclass
class Failure:
    stage: str
    message: str  # para o log e para quem investiga: pode citar o protocolo e códigos
    plain: str = ""

    @property
    def shown(self) -> str:
        """O que a pessoa lê na página."""
        return self.plain or _PLAIN.get(self.stage) or self.message


# Na etapa "authorization" e em "timeout", a mensagem já serve para a pessoa, salvo onde houver `plain`.
_PLAIN = {
    "client_registration": "O Bling não aceitou iniciar a conexão. Tente conectar de novo.",
    "token_exchange": "O Bling não liberou o acesso. Tente conectar de novo.",
    "issuer": "Não foi possível confirmar que a resposta veio do Bling. Por segurança, a conexão foi interrompida.",
    "discovery": "Não foi possível começar a conexão com o Bling. Tente de novo em instantes.",
    "mcp_session": "O Bling não conseguiu responder agora. Tente de novo em instantes.",
    "network": "Não foi possível falar com o Bling. Tente de novo em instantes.",
    "unexpected": "Algo deu errado ao falar com o Bling. Tente de novo em instantes.",
}
_NOT_COMPLETED = "A autorização no Bling não foi concluída. Tente conectar de novo."


def _leaf_exceptions(exc: BaseException) -> list[BaseException]:
    if isinstance(exc, BaseExceptionGroup):
        return [leaf for inner in exc.exceptions for leaf in _leaf_exceptions(inner)]
    return [exc]


def _http_status_suffix(exc: BaseException) -> str:
    match = _HTTP_STATUS.match(str(exc))
    return f" (HTTP {match.group(1)})" if match else ""


def describe_failure(exc: BaseException) -> Failure:
    leaves = _leaf_exceptions(exc)
    # Prefere o erro mais específico quando o grupo tiver vários.
    leaf = next((e for e in leaves if isinstance(e, (OAuthFlowError, MCPError))), leaves[0])
    text = str(leaf)

    if isinstance(leaf, AuthorizationDenied):
        return Failure("authorization", f"Autorização recusada pelo provedor ({leaf.code}).", _NOT_COMPLETED)
    if isinstance(leaf, AuthorizationTimeout):
        return Failure("authorization", "Tempo esgotado aguardando a autorização no navegador.")
    if isinstance(leaf, AuthorizationInProgress):
        return Failure("authorization", "Já existe uma autorização em andamento.")
    if isinstance(leaf, (AuthorizationRequired, ConnectionNotAllowed, ConnectionNotConfirmed)):
        return Failure("authorization", str(leaf))
    if isinstance(leaf, BrowserUnavailable):
        return Failure("authorization", "Não foi possível abrir o navegador.")
    if isinstance(leaf, InvalidAuthorizationUrl):
        return Failure("authorization", "A URL de autorização gerada pelo SDK não tem state válido.", _NOT_COMPLETED)
    if isinstance(leaf, OAuthRegistrationError):
        return Failure("client_registration", "Falha no registro dinâmico do cliente" + _http_status_suffix(leaf) + ".")
    if isinstance(leaf, OAuthTokenError):
        if text.startswith("Token exchange failed"):
            return Failure("token_exchange", "Falha na troca do código por token" + _http_status_suffix(leaf) + ".")
        return Failure("token_exchange", "Resposta de token inválida ou não utilizável.")
    if isinstance(leaf, OAuthFlowError):
        if text.startswith("Authorization response iss mismatch"):
            return Failure("issuer", "O iss do retorno não corresponde ao emissor publicado pelo servidor.")
        if text.startswith("Authorization response missing iss"):
            return Failure("issuer", "O retorno não trouxe o iss que o servidor de autorização anuncia.")
        if text.startswith("Authorization server metadata issuer mismatch"):
            return Failure("issuer", "O emissor dos metadados não corresponde ao servidor de autorização esperado.")
        if text.startswith("State parameter mismatch"):
            return Failure("authorization", "O state recebido não corresponde ao gerado pelo SDK.", _NOT_COMPLETED)
        if text.startswith("Protected resource"):
            return Failure("discovery", "Falha na descoberta dos metadados do recurso protegido.")
        return Failure("authorization", "Falha no fluxo OAuth.", _NOT_COMPLETED)
    if isinstance(leaf, httpx2.TimeoutException) or (isinstance(leaf, MCPError) and leaf.code == REQUEST_TIMEOUT):
        return Failure("timeout", "O Bling não respondeu dentro do tempo limite.")
    if isinstance(leaf, MCPError):
        return Failure("mcp_session", f"O servidor MCP retornou erro (código {leaf.code}).")
    if isinstance(leaf, httpx2.HTTPError):
        return Failure("network", f"Falha de comunicação HTTP ({type(leaf).__name__}).")
    return Failure("unexpected", f"Erro inesperado ({type(leaf).__name__}).")


# --- Execução em segundo plano, uma conexão por vez ---------------------------------


@dataclass
class ConnectionStatus:
    status: str = "idle"  # idle | running | succeeded | failed
    tools: list[str] = field(default_factory=list)
    error: Failure | None = None


_status = ConnectionStatus()
_catalog: list[Tool] = []  # contratos lidos na última conexão concluída
_task: asyncio.Task[None] | None = None
_starter: _AuthorizationMode | None = None  # a conexão em andamento, e quem a começou


def _connecting() -> bool:
    return _task is not None and not _task.done()


def get_status() -> ConnectionStatus:
    return _status


def get_catalog() -> list[Tool]:
    return _catalog


async def _run(mode: _AuthorizationMode) -> None:
    global _status, _catalog
    finished = False
    try:
        tools = await list_tools(mode)
        # De novo: a pessoa pode ter saído enquanto o Bling respondia. Até aqui, `_connecting` impede
        # qualquer consulta com o acesso novo.
        await mode.confirm()
        finished = True
    except Exception as exc:
        failure = describe_failure(exc)
        result = ConnectionStatus(status="failed", error=failure)
        logger.error("Conexão MCP falhou na etapa %s: %s", failure.stage, failure.message)
    else:
        result = ConnectionStatus(status="succeeded", tools=[tool.name for tool in tools])
        logger.info("Conexão MCP concluída: %d ferramentas listadas.", len(tools))
    finally:
        if mode.authorized and not finished:
            # Também ao ser cancelada: um acesso que ninguém confirmou não pode ficar guardado.
            _discard_authorization()
    _status = result
    if finished:
        _catalog = tools


async def _still_running() -> bool:
    """Uma conexão em andamento só segura a vez enquanto quem a começou ainda puder concluí-la."""
    global _status
    task, starter = _task, _starter
    if task is None or task.done() or starter is None:
        return False
    try:
        await starter.confirm()
    except ConnectionNotAllowed as exc:
        # `task`, e não `_task`: durante a espera, outra tentativa pode ter começado, e ela continua.
        if not task.done():
            task.cancel()
            await asyncio.wait([task])
            if _task is task:
                _status = ConnectionStatus(status="failed", error=describe_failure(exc))
    except ConnectionNotConfirmed:
        pass
    return _connecting()


async def current_status() -> ConnectionStatus:
    """Sem conferir quem começou, a página de quem saiu e voltou esperaria uma autorização que já não vale."""
    await _still_running()
    return _status


async def start_connection(allowed: StillAllowed) -> bool:
    """Inicia a conexão em segundo plano. Retorna False se já houver uma em andamento."""
    global _status, _catalog, _task, _starter
    # Depois da espera, outra requisição pode ter começado a dela: por isso a segunda pergunta, sem espera.
    if await _still_running() or _connecting():
        return False
    _status = ConnectionStatus(status="running")
    _catalog = []  # se a tentativa falhar, o catálogo anterior não é apresentado como atual
    _starter = _AuthorizationMode(interactive=True, allowed=allowed)
    _task = asyncio.create_task(_run(_starter))
    return True
