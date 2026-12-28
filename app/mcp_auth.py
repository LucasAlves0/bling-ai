"""A ida ao Bling e a volta: uma tentativa de autorização por empresa, presa à sessão que a começou.

O SDK gera o state e o PKCE e confere state e iss depois de receber o resultado. Aqui o state só escolhe a
tentativa a que um retorno pertence, inclusive uma recusa.
"""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from mcp.client.auth import AuthorizationCodeResult, OAuthFlowError
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from app.access.context import SessionMark
from app.database.errors import DatabaseError

AUTH_TIMEOUT_SECONDS = 300  # para a pessoa autorizar
_BLING_DOMAIN = "bling.com.br"


# Erros da etapa de autorização com mensagens fixas: nunca carregam code, state,
# URLs ou textos vindos do provedor.


class AuthorizationDenied(OAuthFlowError):
    # Códigos de erro do RFC 6749 §4.1.2.1; qualquer outro valor vira "other".
    KNOWN_CODES = frozenset(
        {
            "access_denied",
            "invalid_request",
            "unauthorized_client",
            "unsupported_response_type",
            "invalid_scope",
            "server_error",
            "temporarily_unavailable",
        }
    )

    def __init__(self, provider_error: str) -> None:
        self.code = provider_error if provider_error in self.KNOWN_CODES else "other"
        super().__init__(f"Autorização recusada pelo provedor ({self.code}).")


class AuthorizationTimeout(OAuthFlowError):
    def __init__(self) -> None:
        super().__init__("Tempo esgotado aguardando a autorização no navegador.")


class AuthorizationInProgress(OAuthFlowError):
    def __init__(self) -> None:
        super().__init__("Já existe uma autorização em andamento.")


class AuthorizationRequired(OAuthFlowError):
    def __init__(self) -> None:
        super().__init__("É necessário autorizar o acesso ao Bling. Reconecte por POST /auth/bling/connect.")


class RenewalLost(AuthorizationRequired):
    """A renovação foi pedida e não se sabe o resultado. O código pode ter sido gasto, então o acesso acaba aqui."""

    def __init__(self) -> None:
        OAuthFlowError.__init__(
            self, "Não foi possível confirmar a renovação do acesso ao Bling. Quem administra precisa conectar de novo."
        )


class ConnectionChanged(OAuthFlowError):
    def __init__(self) -> None:
        super().__init__("A conexão com o Bling mudou durante a consulta. Repita a ação.")


class ConnectionNotAllowed(OAuthFlowError):
    def __init__(self) -> None:
        super().__init__("Quem começou a conexão saiu ou não tem mais esse acesso. Conecte de novo.")


class ConnectionNotConfirmed(OAuthFlowError):
    def __init__(self) -> None:
        super().__init__("Não foi possível confirmar quem começou a conexão. Tente de novo.")


class InvalidAuthorizationUrl(OAuthFlowError):
    def __init__(self) -> None:
        super().__init__("A URL de autorização não é do Bling ou não tem um state válido.")


class ScopeNotAccepted(OAuthFlowError):
    def __init__(self) -> None:
        super().__init__("O Bling não ofereceu um acesso só de leitura.")


class OtherAccount(OAuthFlowError):
    def __init__(self) -> None:
        super().__init__(
            "Não foi possível confirmar que esta autorização é da mesma conta do Bling de antes. Nada mudou. "
            "Para usar outra conta, desconecte a atual primeiro."
        )


# Pergunta ao banco se a sessão que começou a conexão ainda vale, com a mesma pessoa, empresa e perfil.
# O retorno do Bling chega em outro endereço, sem o cookie, e não diz quem é.
StillAllowed = Callable[[], Awaitable[bool]]


@dataclass(frozen=True)
class Starter:
    """A sessão que pediu a conexão. Só ela recebe o endereço de autorização."""

    mark: SessionMark
    allowed: StillAllowed

    async def confirm(self) -> None:
        """Na dúvida, não: sem o banco, ninguém garante que a pessoa ainda pode."""
        try:
            allowed = await self.allowed()
        except DatabaseError:
            raise ConnectionNotConfirmed() from None
        if not allowed:
            raise ConnectionNotAllowed()


def from_bling(url: str) -> bool:
    """O endereço veio da descoberta do servidor: antes de levar uma pessoa ou um segredo até ele, confere."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    return parts.scheme == "https" and (host == _BLING_DOMAIN or host.endswith(f".{_BLING_DOMAIN}"))


# Entrega o endereço à página. False se a tentativa já acabou, por outra pessoa ou em outro processo.
Show = Callable[[str, str], Awaitable[bool]]


class Attempt:
    """O que o SDK usa para levar a pessoa ao Bling e esperar a volta."""

    def __init__(self, starter: Starter, show: Show) -> None:
        self.id = uuid.uuid4()
        self.starter = starter
        self._show = show
        self._answer: asyncio.Future[AuthorizationCodeResult] | None = None
        self.watch: asyncio.Task[None] | None = None
        self.woken = asyncio.Event()  # o retorno chegou a este processo: não é preciso esperar a próxima conferência

    @property
    def shown(self) -> bool:
        return self._answer is not None

    async def show(self, authorization_url: str) -> None:
        """redirect_handler do SDK. Quem abre o endereço é o navegador da sessão, que pergunta por ele."""
        states = parse_qs(urlsplit(authorization_url).query).get("state", [])
        if len(states) != 1 or not states[0] or not states[0].isascii() or not from_bling(authorization_url):
            raise InvalidAuthorizationUrl()
        self._answer = asyncio.get_running_loop().create_future()
        if not await self._show(states[0], authorization_url):
            raise ConnectionNotAllowed()

    async def stop_watching(self) -> None:
        if self.watch is not None:
            self.watch.cancel()
            await asyncio.wait([self.watch])

    async def wait(self) -> AuthorizationCodeResult:
        """callback_handler do SDK: espera o retorno e confere a pessoa antes de trocar o código."""
        if self._answer is None:
            raise OAuthFlowError("Nenhuma autorização foi iniciada.")
        try:
            result = await asyncio.wait_for(self._answer, AUTH_TIMEOUT_SECONDS)
        except TimeoutError:
            raise AuthorizationTimeout() from None
        await self.starter.confirm()
        return result

    def settle(self, outcome: AuthorizationCodeResult | Exception) -> None:
        if self._answer is None or self._answer.done():
            return
        if isinstance(outcome, Exception):
            self._answer.set_exception(outcome)
        else:
            self._answer.set_result(outcome)


class StagedTokens:
    """Onde o SDK escreve durante uma tentativa. Nada daqui vale antes de a conexão ser concluída."""

    def __init__(self, client_info: OAuthClientInformationFull | None = None) -> None:
        self.tokens: OAuthToken | None = None
        self.client_info = client_info

    async def get_tokens(self) -> OAuthToken | None:
        return self.tokens

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self.tokens = tokens

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self.client_info

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self.client_info = client_info
