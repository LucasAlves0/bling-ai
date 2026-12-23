"""Proteções HTTP comuns a todas as rotas.

Outro site aberto no mesmo navegador não pode ler dados da API nem disparar ações nela.
"""

from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.datastructures import Headers
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Um domínio externo que aponte para 127.0.0.1 (DNS rebinding) chega com outro Host.
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# A maior mensagem aceita, a do chat, tem 1000 caracteres: em JSON, no máximo 12 KB.
MAX_BODY_BYTES = 16 * 1024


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


class BodyLimitMiddleware:
    """Lê o corpo até o limite antes de entregá-lo, então o tamanho declarado não precisa ser verdade."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in _SAFE_METHODS:
            await self.app(scope, receive, send)
            return
        body, more = bytearray(), True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body += message.get("body", b"")
            more = message.get("more_body", False)
            if len(body) > MAX_BODY_BYTES:
                await JSONResponse({"detail": "Pedido grande demais."}, status_code=413)(scope, receive, send)
                return
        delivered = False

        async def replay() -> Message:
            nonlocal delivered
            if delivered:
                return await receive()
            delivered = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send)


async def explain_validation(_: Request, exc: RequestValidationError) -> JSONResponse:
    """Como a resposta padrão, sem repetir o que foi enviado: pode ser uma senha."""
    detail = [{key: error[key] for key in ("type", "loc", "msg")} for error in exc.errors()]
    return JSONResponse({"detail": detail}, status_code=422)


def install_http_security(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, explain_validation)
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(SameOriginMiddleware)
    # O último middleware adicionado é o primeiro a executar: o Host é conferido antes da origem.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)
