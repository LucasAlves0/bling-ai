"""Proteções HTTP do uso local, enquanto a aplicação não tem login próprio.

Outro site aberto no mesmo navegador não pode ler dados da API nem disparar ações nela.
"""

from urllib.parse import urlsplit

from fastapi import FastAPI
from starlette.datastructures import Headers
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

# Um domínio externo que aponte para 127.0.0.1 (DNS rebinding) chega com outro Host.
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class SameOriginMiddleware:
    """Recusa ações com Origin de outro site. Clientes sem Origin, como o PowerShell, seguem."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] not in _SAFE_METHODS:
            headers = Headers(scope=scope)
            origin = headers.get("origin")
            if origin is not None and urlsplit(origin).netloc != headers.get("host"):
                response = JSONResponse({"detail": "Origem não permitida."}, status_code=403)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def install_http_security(app: FastAPI) -> None:
    app.add_middleware(SameOriginMiddleware)
    # O último middleware adicionado é o primeiro a executar: o Host é conferido antes da origem.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)
