"""Toda rota precisa de uma classificação, seja qual for a forma de criá-la.

A classificação ainda não protege: as rotas só passam a exigir uma sessão na entrega 4.2.2.
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from fastapi import APIRouter, FastAPI
from fastapi.staticfiles import StaticFiles
from isolation import block_external_access
from starlette.responses import PlainTextResponse

from app.main import app
from app.route_rules import MOUNTS, RULES, RouteAccess, RouteMap, RoutesNotClassified, Rule, check_routes
from app.web import STATIC_DIR

block_external_access()

ROOT = Path(__file__).parents[1]
# Repetido por extenso de propósito: mudar a classe de uma rota precisa ser uma decisão, e não um descuido.
COMMERCIAL = {
    "POST /auth/bling/connect",
    "GET /auth/bling/status",
    "GET /auth/bling/tools",
    "GET /pedidos/vendas",
    "GET /pedidos/vendas/situacoes",
    "GET /pedidos/vendas/total",
    "GET /pedidos/vendas/{id_pedido}",
    "POST /chat",
}
PUBLIC = {
    "GET /",
    "GET /convite",
    "GET /health",
    "GET /ready",
    "POST /convites/consulta",
    "POST /convites/aceite",
    "GET /auth/bling/callback",
}
DEVELOPMENT = {"GET /docs", "GET /docs/oauth2-redirect", "GET /redoc", "GET /openapi.json"}
OPEN = Rule(RouteAccess.PUBLIC, "Teste")
READY = Rule(RouteAccess.READY, "Teste")


async def answer() -> str:
    return "ok"


def plain(_) -> PlainTextResponse:
    return PlainTextResponse("ok")


def bare() -> FastAPI:
    return FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


class TableTests(unittest.TestCase):
    def test_every_route_of_the_application_is_classified(self):
        self.assertIsInstance(app.state.routes, RouteMap)
        self.assertEqual((len(check_routes(app)), len(MOUNTS)), (19, 1))

    def test_each_route_has_the_approved_class(self):
        found = {access: {name for name, rule in RULES.items() if rule.access is access} for access in RouteAccess}
        self.assertEqual(
            found,
            {
                RouteAccess.PUBLIC: PUBLIC,
                RouteAccess.COMMERCIAL: COMMERCIAL,
                RouteAccess.DEVELOPMENT: DEVELOPMENT,
                RouteAccess.ANY_SESSION: set(),
                RouteAccess.READY: set(),
            },
        )

    def test_what_the_page_calls_alone_does_not_count_as_activity(self):
        automatic = {name for name, rule in RULES.items() if not rule.activity}
        self.assertEqual(automatic, {"GET /auth/bling/status", "GET /pedidos/vendas/situacoes"})
        page = "".join(path.read_text(encoding="utf-8") for path in STATIC_DIR.glob("*.js"))
        for name in automatic:  # se a página mudar de rota, a lista acima precisa ser revista
            self.assertIn(name.removeprefix("GET "), page)

    def test_rules_need_a_reason_and_a_meaning(self):
        with self.assertRaisesRegex(ValueError, "motivo"):
            Rule(RouteAccess.PUBLIC, " ")
        with self.assertRaisesRegex(ValueError, "sessão"):
            Rule(RouteAccess.PUBLIC, "Teste", recent_password=True)


class StartupTests(unittest.TestCase):
    def test_application_does_not_start_with_an_unclassified_route(self):
        """Em outro processo, como o Uvicorn faria, em uma pasta sem .env."""
        program = "import app.route_rules as r; r.RULES.pop('POST /chat'); import app.main"
        kept = {k: v for k, v in os.environ.items() if not k.upper().startswith(("POSTGRES_", "OPENAI_", "BLING_"))}
        with tempfile.TemporaryDirectory() as folder:
            result = subprocess.run(  # noqa: S603
                [sys.executable, "-c", program],
                cwd=folder,
                env=kept | {"PYTHONPATH": str(ROOT), "PYTHONUTF8": "1"},
                capture_output=True,
                encoding="utf-8",
                timeout=60,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("POST /chat: sem classificação", result.stderr)


class CheckTests(unittest.TestCase):
    def problems(self, application: FastAPI, rules=None, mounts=None) -> list[str]:
        with self.assertRaises(RoutesNotClassified) as caught:
            check_routes(application, rules or {}, mounts or {})
        return caught.exception.problems

    def test_routes_of_every_origin_are_found(self):
        application, outer, inner = bare(), APIRouter(prefix="/a"), APIRouter(prefix="/b")
        inner.add_api_route("/aninhada/{x}", answer)
        outer.include_router(inner)
        application.include_router(outer)
        application.add_api_route("/direta", answer)
        application.add_api_route("/varios", answer, methods=["GET", "POST"])
        application.add_api_route("/oculta", answer, include_in_schema=False)
        application.add_route("/avulsa", plain)
        names = ["GET /a/b/aninhada/{x}", "GET /direta", "GET /varios", "POST /varios", "GET /oculta", "GET /avulsa"]
        self.assertEqual(self.problems(application), [f"{name}: sem classificação" for name in names])
        self.assertEqual(len(check_routes(application, dict.fromkeys(names, OPEN), {})), 6)

    def test_automatic_documentation_is_found(self):
        self.assertEqual({p.partition(":")[0] for p in self.problems(FastAPI())}, DEVELOPMENT)

    def test_mounted_applications_are_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            for mounted in (FastAPI(), StaticFiles(directory=folder)):
                application = bare()
                application.mount("/static", mounted)
                self.assertEqual(self.problems(application), ["/static: aplicação montada sem classificação"])
                wrong = self.problems(application, mounts={"/static": STATIC_DIR})
                self.assertEqual(wrong, ["/static: só a pasta static pode ser montada aqui"])
            router, application = APIRouter(), bare()
            router.mount("/dentro", FastAPI())
            application.include_router(router, prefix="/x")
            self.assertRegex(self.problems(application)[0], "/dentro: aplicação montada sem classificação")
        application = bare()
        application.mount("/static", StaticFiles(directory=STATIC_DIR))
        check_routes(application, {}, MOUNTS)

    def test_kinds_without_a_treatment_are_refused(self):
        with_socket, with_host = bare(), bare()
        with_socket.add_api_websocket_route("/aviso", answer)
        with_host.host("outro.example", FastAPI())
        for application, kind in ((with_socket, "WebSocket"), (with_host, "Host")):
            found = self.problems(application, {"GET /aviso": OPEN})
            self.assertRegex(found[0], f"{kind}.*sem tratamento")

    def test_frontend_pages_are_refused(self):
        """O FastAPI não as mostra em `app.routes`; sem isto, entrariam sem ninguém ver."""
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "index.html").write_text("oi", encoding="utf-8")
            direct, router, included = bare(), APIRouter(), bare()
            direct.frontend("/tela", directory=folder)
            router.frontend("/tela", directory=folder)
            included.include_router(router)
            for application in (direct, included):
                self.assertEqual(list(application.routes) == [], application is direct)
                self.assertTrue(any("app.frontend()" in p for p in self.problems(application)))

    def test_incompatible_version_of_fastapi_is_refused(self):
        """Se uma atualização mudar o nome interno, este erro aparece no lugar de uma falha silenciosa."""
        application = bare()
        self.assertTrue(hasattr(application.router, "_iter_low_priority_routes"))
        application.router = SimpleNamespace(routes=[])
        with self.assertRaisesRegex(RoutesNotClassified, "esta versão do FastAPI"):
            check_routes(application, {}, {})

    def test_routes_outside_the_routers_cannot_ask_for_a_session(self):
        application = bare()
        application.add_route("/avulsa", plain)
        self.assertRegex(self.problems(application, {"GET /avulsa": READY})[0], "não teria a sessão conferida")

    def test_table_and_application_must_be_the_same(self):
        application = bare()
        for _ in range(2):
            application.add_api_route("/repetida", answer)
        found = self.problems(application, {"GET /repetida": OPEN, "GET /antiga": OPEN}, {"/pasta": STATIC_DIR})
        self.assertEqual(
            found,
            [
                "GET /repetida: registrada duas vezes, e a primeira esconde a outra",
                "/pasta: classificada, mas não existe",
                "GET /antiga: classificada, mas não existe",
            ],
        )

    def test_same_route_under_two_paths_is_refused(self):
        router, application = APIRouter(), bare()
        router.add_api_route("/x", answer)
        for prefix in ("/a", "/b"):
            application.include_router(router, prefix=prefix)
        found = self.problems(application, {"GET /a/x": OPEN, "GET /b/x": READY})
        self.assertEqual(found, ["GET /b/x: a mesma rota aparece com outro caminho"])


if __name__ == "__main__":
    unittest.main()
