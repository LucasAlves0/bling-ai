import asyncio
import webbrowser

from mcp.client.auth import AuthorizationCodeResult, OAuthFlowError
from mcp.shared.auth import OAuthToken, OAuthClientInformationFull

AUTH_TIMEOUT_SECONDS = 300

# Tentativa de autorização em andamento (uma por vez, no mesmo processo).
_pending: asyncio.Future[AuthorizationCodeResult] | None = None


class InMemoryTokenStorage():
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


async def open_browser(authorization_url: str) -> None:
    webbrowser.open(authorization_url)


def begin_authorization() -> None:
    """Abre uma nova tentativa. Deve ser chamada antes de enviar o usuário ao navegador."""
    global _pending
    if _pending is not None and not _pending.done():
        raise RuntimeError("Já existe uma autorização em andamento.")
    _pending = asyncio.get_running_loop().create_future()


def deliver_authorization(result: AuthorizationCodeResult) -> bool:
    """Entrega o retorno do provedor. Retorna False se não há tentativa ativa."""
    if _pending is None or _pending.done():
        return False
    _pending.set_result(result)
    return True


def fail_authorization(error: Exception) -> bool:
    """Encerra a tentativa com erro (ex.: recusa). Retorna False se não há tentativa ativa."""
    if _pending is None or _pending.done():
        return False
    _pending.set_exception(error)
    return True


async def wait_for_authorization(timeout: float = AUTH_TIMEOUT_SECONDS) -> AuthorizationCodeResult:
    """Aguarda o callback. Sem argumentos, serve como callback_handler do SDK."""
    global _pending
    if _pending is None:
        raise OAuthFlowError("Nenhuma autorização foi iniciada.")
    try:
        return await asyncio.wait_for(_pending, timeout)
    except TimeoutError:
        raise OAuthFlowError("Tempo esgotado aguardando a autorização.") from None
    finally:
        _pending = None