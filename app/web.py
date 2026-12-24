"""Interface do navegador: arquivos estáticos servidos pela própria API."""

import mimetypes
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

STATIC_DIR = Path(__file__).parent / "static"

# Só recursos desta aplicação: nada de scripts externos, e a página não abre em outro site.
CONTENT_SECURITY_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; "
    "font-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


class _FreshStaticFiles(StaticFiles):
    """O navegador confere se o arquivo mudou antes de usar a cópia guardada."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


def _page(name: str) -> FileResponse:
    return FileResponse(
        STATIC_DIR / name,
        headers={
            "Content-Security-Policy": CONTENT_SECURITY_POLICY,
            "Cache-Control": "no-store",  # as páginas recebem senhas, e o "voltar" não pode mostrar uma cópia
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        },
    )


def install_web_interface(app: FastAPI) -> None:
    # O registro do Windows pode associar .js a text/plain, e o navegador recusaria os módulos.
    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("font/woff", ".woff")
    app.mount("/static", _FreshStaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return _page("index.html")

    @app.get("/confirmar-email", include_in_schema=False)
    async def email_link() -> FileResponse:
        # A mesma página: o link só vale para quem entrou, e ela já sabe entrar.
        return _page("index.html")

    @app.get("/novo-email", include_in_schema=False)
    async def new_email_link() -> FileResponse:
        return _page("index.html")  # pelo mesmo motivo

    @app.get("/redefinir-senha", include_in_schema=False)
    async def password_link() -> FileResponse:
        return _page("password.html")

    @app.get("/convite", include_in_schema=False)
    async def invitation() -> FileResponse:
        return _page("invitation.html")
