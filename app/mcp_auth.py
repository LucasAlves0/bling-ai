import asyncio
import secrets
import webbrowser
from dataclasses import dataclass
from enum import Enum
from urllib.parse import parse_qs, urlparse

from mcp.client.auth import AuthorizationCodeResult, OAuthFlowError
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

AUTH_TIMEOUT_SECONDS = 300


class InMemoryTokenStorage:
    def __init__(self) -> None:
        self.tokens: OAuthToken | None = None
        self.client_info: OAuthClientInformationFull | None = None

    async def get_tokens(self) -> OAuthToken | None:
        return self.tokens

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self.tokens = tokens

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self.client_info

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self.client_info = client_info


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


class BrowserUnavailable(OAuthFlowError):
    def __init__(self) -> None:
        super().__init__("Não foi possível abrir o navegador para a autorização.")


class AuthorizationRequired(OAuthFlowError):
    def __init__(self) -> None:
        super().__init__("É necessário autorizar o acesso ao Bling. Reconecte por POST /auth/bling/connect.")


class ConnectionNotAllowed(OAuthFlowError):
    def __init__(self) -> None:
        super().__init__("Quem começou a conexão saiu ou não tem mais esse acesso. Conecte de novo.")


class ConnectionNotConfirmed(OAuthFlowError):
    def __init__(self) -> None:
        super().__init__("Não foi possível confirmar quem começou a conexão. Tente de novo.")


class InvalidAuthorizationUrl(OAuthFlowError):
    def __init__(self) -> None:
        super().__init__("A URL de autorização gerada não contém um state válido.")


async def open_browser(authorization_url: str) -> None:
    if not webbrowser.open(authorization_url):
        raise BrowserUnavailable()


# --- Ligação entre o callback HTTP e o fluxo OAuth do SDK -------------------------
#
# Uma tentativa por vez, no mesmo processo. O SDK gera o state e o coloca na URL que
# passa ao redirect_handler; guardamos esse valor para que o callback só entregue um
# resultado (ou uma recusa) à tentativa a que ele pertence. O SDK continua validando
# state e iss depois de receber o resultado.


@dataclass(eq=False)
class AuthorizationAttempt:
    state: str
    future: asyncio.Future[AuthorizationCodeResult]


class Delivery(Enum):
    DELIVERED = "delivered"
    NO_ATTEMPT = "no_attempt"
    STATE_MISMATCH = "state_mismatch"


_attempt: AuthorizationAttempt | None = None


def begin_authorization(state: str) -> AuthorizationAttempt:
    """Abre uma tentativa para o state gerado pelo SDK."""
    global _attempt
    if _attempt is not None and not _attempt.future.done():
        raise AuthorizationInProgress()
    _attempt = AuthorizationAttempt(state=state, future=asyncio.get_running_loop().create_future())
    return _attempt


def release_authorization(attempt: AuthorizationAttempt) -> None:
    """Libera a tentativa somente se ela ainda for a ativa."""
    global _attempt
    if _attempt is attempt:
        _attempt = None
    if not attempt.future.done():
        attempt.future.cancel()


def _state_matches(received: str | None, expected: str) -> bool:
    """Compara em tempo constante; ausente ou fora de ASCII conta como divergente."""
    if received is None or not received.isascii():
        return False
    return secrets.compare_digest(received.encode("ascii"), expected.encode("ascii"))


def _active_attempt_for(state: str | None) -> AuthorizationAttempt | Delivery:
    attempt = _attempt
    if attempt is None or attempt.future.done():
        return Delivery.NO_ATTEMPT
    if not _state_matches(state, attempt.state):
        return Delivery.STATE_MISMATCH
    return attempt


def deliver_authorization(result: AuthorizationCodeResult) -> Delivery:
    """Entrega code/state/iss à tentativa cujo state confere."""
    attempt = _active_attempt_for(result.state)
    if isinstance(attempt, Delivery):
        return attempt
    attempt.future.set_result(result)
    return Delivery.DELIVERED


def fail_authorization(state: str | None, error: Exception) -> Delivery:
    """Encerra com erro (ex.: recusa) a tentativa cujo state confere."""
    attempt = _active_attempt_for(state)
    if isinstance(attempt, Delivery):
        return attempt
    attempt.future.set_exception(error)
    return Delivery.DELIVERED


async def redirect_to_authorization(authorization_url: str) -> None:
    """redirect_handler do SDK: registra o state da URL e abre o navegador."""
    states = parse_qs(urlparse(authorization_url).query).get("state", [])
    if len(states) != 1 or not states[0] or not states[0].isascii():
        raise InvalidAuthorizationUrl()

    attempt = begin_authorization(states[0])
    try:
        await open_browser(authorization_url)
    except BaseException:
        release_authorization(attempt)
        raise


async def wait_for_authorization(timeout: float = AUTH_TIMEOUT_SECONDS) -> AuthorizationCodeResult:
    """callback_handler do SDK: aguarda o callback da tentativa aberta no redirect_handler."""
    attempt = _attempt
    if attempt is None:
        raise OAuthFlowError("Nenhuma autorização foi iniciada.")
    try:
        return await asyncio.wait_for(attempt.future, timeout)
    except TimeoutError:
        raise AuthorizationTimeout() from None
    finally:
        release_authorization(attempt)
