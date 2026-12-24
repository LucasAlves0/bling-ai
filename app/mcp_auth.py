"""A ida ao Bling e a volta: uma tentativa de autorização por empresa, presa à sessão que a começou.

O SDK gera o state e o PKCE e confere state e iss depois de receber o resultado. Aqui o state só escolhe a
tentativa a que um retorno pertence, inclusive uma recusa.
"""

import asyncio
import secrets
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum
from urllib.parse import parse_qs, urlsplit

from mcp.client.auth import AuthorizationCodeResult, OAuthFlowError
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from app.database.errors import DatabaseError

AUTH_TIMEOUT_SECONDS = 300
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
            "Não foi possível confirmar que esta autorização é da mesma conta do Bling de antes. Nada mudou."
        )


# Pergunta ao banco se a sessão que começou a conexão ainda vale, com a mesma pessoa, empresa e perfil.
# O retorno do Bling chega em outro endereço, sem o cookie, e não diz quem é.
StillAllowed = Callable[[], Awaitable[bool]]


@dataclass(frozen=True)
class Starter:
    """A sessão que pediu a conexão. Só ela recebe o endereço de autorização."""

    session_id: uuid.UUID
    allowed: StillAllowed

    async def confirm(self) -> None:
        """Na dúvida, não: sem o banco, ninguém garante que a pessoa ainda pode."""
        try:
            allowed = await self.allowed()
        except DatabaseError:
            raise ConnectionNotConfirmed() from None
        if not allowed:
            raise ConnectionNotAllowed()


class Delivery(Enum):
    DELIVERED = "delivered"
    NO_ATTEMPT = "no_attempt"
    STATE_MISMATCH = "state_mismatch"


def from_bling(url: str) -> bool:
    """O endereço veio da descoberta do servidor: antes de levar uma pessoa ou um segredo até ele, confere."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    return parts.scheme == "https" and (host == _BLING_DOMAIN or host.endswith(f".{_BLING_DOMAIN}"))


class Attempt:
    """O que o SDK usa para levar a pessoa ao Bling e esperar a volta."""

    def __init__(self, starter: Starter, pending: "PendingAuthorizations") -> None:
        self.starter = starter
        self._pending = pending
        self._answer: asyncio.Future[AuthorizationCodeResult] | None = None
        self.state: str | None = None
        self.url: str | None = None  # existe só enquanto a pessoa precisa dele

    async def show(self, authorization_url: str) -> None:
        """redirect_handler do SDK. Quem abre o endereço é o navegador da sessão, que pergunta por ele."""
        states = parse_qs(urlsplit(authorization_url).query).get("state", [])
        if len(states) != 1 or not states[0] or not states[0].isascii() or not from_bling(authorization_url):
            raise InvalidAuthorizationUrl()
        self._answer = asyncio.get_running_loop().create_future()
        self.state, self.url = states[0], authorization_url
        self._pending.add(self)

    async def wait(self) -> AuthorizationCodeResult:
        """callback_handler do SDK: espera o retorno e confere a pessoa antes de trocar o código."""
        if self._answer is None:
            raise OAuthFlowError("Nenhuma autorização foi iniciada.")
        try:
            result = await asyncio.wait_for(self._answer, AUTH_TIMEOUT_SECONDS)
        except TimeoutError:
            raise AuthorizationTimeout() from None
        finally:
            self.close()
        await self.starter.confirm()
        return result

    @property
    def waiting(self) -> bool:
        return self._answer is not None and not self._answer.done()

    def settle(self, outcome: AuthorizationCodeResult | Exception) -> None:
        assert self._answer is not None  # noqa: S101 (só uma tentativa em `waiting` chega aqui)
        self.url = None
        if isinstance(outcome, Exception):
            self._answer.set_exception(outcome)
        else:
            self._answer.set_result(outcome)

    def close(self) -> None:
        self.url = None
        self._pending.remove(self)
        if self._answer is not None and not self._answer.done():
            self._answer.cancel()


class PendingAuthorizations:
    """As tentativas de todas as empresas que esperam um retorno. O state diz de qual é."""

    def __init__(self) -> None:
        self._attempts: list[Attempt] = []

    def add(self, attempt: Attempt) -> None:
        self._attempts.append(attempt)

    def remove(self, attempt: Attempt) -> None:
        if attempt in self._attempts:
            self._attempts.remove(attempt)

    def deliver(self, state: str | None, outcome: AuthorizationCodeResult | Exception) -> Delivery:
        """Entrega o retorno uma única vez, e só à tentativa cujo state confere."""
        waiting = [attempt for attempt in self._attempts if attempt.waiting]
        if not waiting:
            return Delivery.NO_ATTEMPT
        for attempt in waiting:
            if _state_matches(state, attempt.state or ""):
                attempt.settle(outcome)
                return Delivery.DELIVERED
        return Delivery.STATE_MISMATCH


def _state_matches(received: str | None, expected: str) -> bool:
    """Compara em tempo constante; ausente ou fora de ASCII conta como divergente."""
    if not received or not received.isascii():
        return False
    return secrets.compare_digest(received.encode("ascii"), expected.encode("ascii"))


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
