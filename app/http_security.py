"""Proteções HTTP comuns a todas as rotas.

Outro site aberto no mesmo navegador não pode ler dados da API nem disparar ações nela.
"""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.datastructures import Headers
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Um domínio externo que aponte para 127.0.0.1 (DNS rebinding) chega com outro Host.
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]
# O prefixo faz o próprio navegador recusar o cookie sem Secure, com Domain ou com outro Path.
# Nenhuma rota o cria antes da entrega 4.2.2.
SESSION_COOKIE = "__Host-sessao"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# A maior mensagem aceita, a do chat, tem 1000 caracteres: em JSON, no máximo 12 KB.
MAX_BODY_BYTES = 16 * 1024


class SameOriginMiddleware:
    """Recusa ações vindas de outra origem: esquema, endereço e porta precisam ser os desta página.

    Sem sessão, clientes que não informam a origem, como o PowerShell, seguem. Com o cookie da sessão,
    a requisição precisa provar de onde veio: o navegador envia esse cookie também a partir de outra
    porta do mesmo endereço.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        action = scope["type"] == "http" and scope["method"] not in _SAFE_METHODS
        if action and self._comes_from_elsewhere(scope):
            await JSONResponse({"detail": "Origem não permitida."}, status_code=403)(scope, receive, send)
            return
        await self.app(scope, receive, send)

    @staticmethod
    def _comes_from_elsewhere(scope: Scope) -> bool:
        headers = Headers(scope=scope)
        origin, site = headers.get("origin"), headers.get("sec-fetch-site")
        if origin is not None and origin != f"{scope['scheme']}://{headers.get('host')}":
            return True
        if not any(SESSION_COOKIE in value for value in headers.getlist("cookie")):
            return False
        # O navegador preenche Sec-Fetch-Site, e a página não consegue mudá-lo. "same-site" inclui
        # outras portas, então não basta.
        return origin is None if site is None else site != "same-origin"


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
