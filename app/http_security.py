"""Proteções HTTP comuns a todas as rotas.

Outro site aberto no mesmo navegador não pode ler dados da API nem disparar ações nela.
"""

import asyncio
import re
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse, RedirectResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Um domínio externo que aponte para 127.0.0.1 (DNS rebinding) chega com outro Host.
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]
# O que ainda responde em 127.0.0.1: a volta do Bling, registrada com esse endereço, e as verificações.
LOOPBACK_PATHS = frozenset({"/auth/bling/callback", "/health", "/ready"})
# O prefixo faz o próprio navegador recusar o cookie sem Secure, com Domain ou com outro Path.
SESSION_COOKIE = "__Host-sessao"
# Em que sessão e em que empresa a aba está. O cookie é de todas; isto, só da que fez o pedido.
CONTEXT_HEADER = "Teseu-Contexto"
# Reconhece um computador já autorizado. Sozinho não abre nada: vale só com a sessão da pessoa certa.
COMPUTER_COOKIE = "__Host-computador"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# A maior mensagem aceita, a do chat, tem 1000 caracteres: em JSON, no máximo 12 KB.
MAX_BODY_BYTES = 16 * 1024
# Para o corpo inteiro, e não para cada pedaço: um byte de vez em quando renovaria o prazo para sempre.
BODY_SECONDS = 15
# A única exceção: quem lê este corpo é a rota, aos poucos e até o limite dela, depois de conferir a sessão.
UPLOAD_PATH = re.compile(r"/conversas/[0-9a-fA-F-]{36}/anexos|/base-tecnica/biblioteca(?:/[0-9a-fA-F-]{36}/versao)?")


class SameOriginMiddleware:
    """Recusa ações vindas de outra origem: esquema, endereço e porta precisam ser os desta página.

    Sem sessão, clientes que não informam a origem, como o PowerShell, seguem. Com o cookie da sessão,
    a requisição precisa provar de onde veio: o navegador envia esse cookie também a partir de outra
    porta do mesmo endereço.

    `origin` é o endereço configurado. Sem ele, vale o Host recebido, já conferido antes.
    """

    def __init__(self, app: ASGIApp, origin: str | None = None) -> None:
        self.app, self.origin = app, origin

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        action = scope["type"] == "http" and scope["method"] not in _SAFE_METHODS
        if action and self._comes_from_elsewhere(scope):
            await JSONResponse({"detail": "Origem não permitida."}, status_code=403)(scope, receive, send)
            return
        await self.app(scope, receive, send)

    def _comes_from_elsewhere(self, scope: Scope) -> bool:
        headers = Headers(scope=scope)
        origin, site = headers.get("origin"), headers.get("sec-fetch-site")
        if origin is not None and origin != (self.origin or f"{scope['scheme']}://{headers.get('host')}"):
            return True
        # O navegador preenche Sec-Fetch-Site, e a página não consegue mudá-lo. "same-site" inclui
        # outras portas, então não basta. Vale também sem cookie: outro site não pode começar um login.
        if site is not None:
            return site != "same-origin"
        return origin is None and any(SESSION_COOKIE in value for value in headers.getlist("cookie"))


class PublicAddressMiddleware:
    """Um endereço só para a página e a API: o cookie da sessão pertence a ele.

    Páginas abertas em 127.0.0.1 são levadas para lá. O resto recebe 421, que diz ao cliente que ele
    procurou o endereço errado: um redirecionamento repetiria uma ação sem a pessoa perceber.
    """

    def __init__(self, app: ASGIApp, public_url: str) -> None:
        self.app, self.public_url, self.host = app, public_url, urlsplit(public_url).netloc

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or Headers(scope=scope).get("host", "").lower() == self.host
            or scope["path"] in LOOPBACK_PATHS
        ):
            await self.app(scope, receive, send)
            return
        if scope["method"] in ("GET", "HEAD") and scope["path"] in ("/", "/convite", "/docs", "/redoc"):
            # O código do convite vem depois do "#", que o navegador mantém ao redirecionar.
            response = RedirectResponse(self.public_url + scope["path"], 307, {"Cache-Control": "no-store"})
        else:
            response = JSONResponse({"detail": f"Use o endereço {self.public_url}."}, status_code=421)
        await response(scope, receive, send)


class NoStoreMiddleware:
    """Nenhuma cópia das respostas no navegador, a não ser que a rota diga outra coisa."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def with_header(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).setdefault("cache-control", "no-store")
            await send(message)

        await self.app(scope, receive, with_header if scope["type"] == "http" else send)


class BodyLimitMiddleware:
    """Lê o corpo até o limite antes de entregá-lo, então o tamanho declarado não precisa ser verdade.

    Quem não termina de enviar em `seconds` recebe 408. Até lá, nenhuma rota, sessão ou conexão com o banco foi usada.
    """

    def __init__(self, app: ASGIApp, seconds: float = BODY_SECONDS) -> None:
        self.app, self.seconds = app, seconds

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        upload = scope["type"] == "http" and scope["method"] == "POST" and UPLOAD_PATH.fullmatch(scope["path"])
        if scope["type"] != "http" or scope["method"] in _SAFE_METHODS or upload:
            await self.app(scope, receive, send)
            return
        body, more = bytearray(), True
        try:
            async with asyncio.timeout(self.seconds):
                while more:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    body += message.get("body", b"")
                    more = message.get("more_body", False)
                    if len(body) > MAX_BODY_BYTES:
                        break
        except TimeoutError:
            await self._refuse(408, "O pedido demorou demais para chegar.")(scope, receive, send)
            return
        if len(body) > MAX_BODY_BYTES:
            await self._refuse(413, "Pedido grande demais.")(scope, receive, send)
            return
        delivered = False

        async def replay() -> Message:
            nonlocal delivered
            if delivered:
                return await receive()
            delivered = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send)

    @staticmethod
    def _refuse(status: int, detail: str) -> JSONResponse:
        # O resto do corpo ainda pode chegar: a conexão não serve para outro pedido.
        return JSONResponse({"detail": detail}, status_code=status, headers={"Connection": "close"})


async def explain_validation(_: Request, exc: RequestValidationError) -> JSONResponse:
    """Como a resposta padrão, sem repetir o que foi enviado: pode ser uma senha."""
    detail = [{key: error[key] for key in ("type", "loc", "msg")} for error in exc.errors()]
    return JSONResponse({"detail": detail}, status_code=422)


def install_http_security(app: FastAPI, public_url: str | None = None) -> None:
    """Sem `public_url`, a aplicação responde no endereço local em que foi iniciada."""
    app.add_exception_handler(RequestValidationError, explain_validation)
    # O último middleware adicionado é o primeiro a executar: o Host é conferido antes da origem.
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(SameOriginMiddleware, origin=public_url)
    hosts = list(ALLOWED_HOSTS)
    if public_url is not None:
        hosts.append(urlsplit(public_url).hostname)
        app.add_middleware(PublicAddressMiddleware, public_url=public_url)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    if public_url is not None:
        app.add_middleware(NoStoreMiddleware)
