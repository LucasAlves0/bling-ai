"""A conferência da sessão nas rotas e o cookie, em uma aplicação só destes testes.

A aplicação real ainda não usa `SessionGuard`: ele é ligado na entrega 4.2.2.
"""

import unittest
import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import APIRouter, Depends, FastAPI, Request
from isolation import block_external_access
from starlette.responses import Response

from app.access.sessions import CurrentSession, SessionIncomplete, Step, read_session
from app.config import AccessSettings
from app.database.engine import install_database
from app.http_security import SESSION_COOKIE, install_http_security
from app.main import app as real_app
from app.route_rules import RouteAccess, Rule, check_routes
from app.routers import guard
from app.routers.guard import SessionGuard, clear_session_cookie, set_session_cookie

block_external_access()

PERSON, COMPANY = uuid.uuid4(), uuid.uuid4()
SETTINGS = AccessSettings(_env_file=None)
LIVE = Step.EMAIL, Step.SECOND_FACTOR, Step.ENROLLMENT, Step.COMPANY, Step.READY
DEAD = Step.NONE, Step.ENDED, Step.EXPIRED
RULES = {
    "GET /aberta": Rule(RouteAccess.PUBLIC, "Teste"),
    "GET /dev": Rule(RouteAccess.DEVELOPMENT, "Teste"),
    "POST /sair": Rule(RouteAccess.LEAVING, "Teste"),
    "GET /entrada": Rule(RouteAccess.ANY_SESSION, "Teste"),
    "GET /conta": Rule(RouteAccess.READY, "Teste"),
    "GET /situacao": Rule(RouteAccess.READY, "Teste", activity=False),
    "POST /senha": Rule(RouteAccess.READY, "Teste", recent_password=True),
    "HEAD /existe": Rule(RouteAccess.READY, "Teste"),
    "GET /existe": Rule(RouteAccess.PUBLIC, "Teste"),
    "GET /loja/pedidos/{numero}": Rule(RouteAccess.COMMERCIAL, "Teste"),
}


def session(step: Step, minutes: float = 0) -> CurrentSession:
    if not step.alive:
        return CurrentSession(step)
    return CurrentSession(step, uuid.uuid4(), PERSON, COMPANY, None, timedelta(minutes=minutes))


class GuardTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.commercial, self.identified = AsyncMock(return_value=True), []

        async def conferred(request: guard.Request) -> None:
            await self.guard(request)

        self.app = app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, dependencies=[Depends(conferred)])
        install_http_security(app)
        inner, outer = APIRouter(prefix="/pedidos"), APIRouter(prefix="/loja")
        inner.add_api_route("/{numero}", self.answer)
        outer.include_router(inner)
        app.include_router(outer)
        for name in RULES:
            method, path = name.split()
            if not path.startswith("/loja"):
                app.add_api_route(path, self.answer, methods=[method])
        self.guard = SessionGuard(check_routes(app, RULES, {}), SETTINGS, self.commercial)
        app.state.database = SimpleNamespace()
        self.read = patch.object(guard, "read_session", AsyncMock(return_value=session(Step.NONE)))
        self.reading = self.read.start()
        self.addCleanup(self.read.stop)
        self.http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="https://127.0.0.1"
        )
        self.addAsyncCleanup(self.http.aclose)

    async def answer(self, request: Request) -> str:
        self.identified.append(hasattr(request.state, "session"))
        return "conteudo-reservado"

    async def status(self, name: str, current: CurrentSession, **options) -> int:
        self.reading.return_value = current
        method, path = name.split()
        response = await self.http.request(method, path.replace("{numero}", "7"), **options)
        answered = response.status_code == 200 and method != "HEAD"  # HEAD não leva o conteúdo
        self.assertEqual("conteudo-reservado" in response.text, answered)
        return response.status_code


class GuardTests(GuardTestCase):
    async def test_every_step_against_every_kind_of_route(self):
        for step in Step:
            for name, rule in RULES.items():
                expected = 200
                if rule.access is RouteAccess.LEAVING:
                    pass  # quem confere o código é a operação de sair
                elif rule.needs_session and step in DEAD:
                    expected = 401
                elif rule.access in (RouteAccess.READY, RouteAccess.COMMERCIAL) and step is not Step.READY:
                    expected = 403
                with self.subTest(step=step, route=name):
                    self.assertEqual(await self.status(name, session(step)), expected)
        self.assertEqual({*LIVE, *DEAD}, set(Step))

    async def test_leaving_reaches_the_operation_without_becoming_public(self):
        """O código não é lido antes, porque pode ter sido trocado agora. A origem continua exigida."""
        cookie = {"cookie": f"{SESSION_COOKIE}=trocado"}
        for headers, expected in (
            (cookie | {"sec-fetch-site": "same-origin"}, 200),
            (cookie, 403),
            (cookie | {"sec-fetch-site": "same-site"}, 403),
            (cookie | {"origin": "https://outro.example"}, 403),
            ({"origin": "https://outro.example"}, 403),
        ):
            with self.subTest(headers=headers):
                self.assertEqual(await self.status("POST /sair", session(Step.NONE), headers=headers), expected)
        self.reading.assert_not_awaited()
        self.assertEqual(self.identified, [False])  # chegou uma vez, e sem sessão nem identidade

    async def test_unknown_step_is_no_session(self):
        self.assertIs(Step("etapa_futura"), Step.NONE)
        self.assertEqual(await self.status("GET /conta", session(Step("etapa_futura"))), 401)

    async def test_commercial_routes_also_ask_who_the_person_is(self):
        self.commercial.return_value = False
        ready = session(Step.READY)
        self.assertEqual(await self.status("GET /loja/pedidos/{numero}", ready), 403)
        identity = self.commercial.await_args.args[1]
        self.assertEqual((identity.user_id, identity.company_id), (PERSON, COMPANY))
        self.assertEqual(await self.status("GET /conta", ready), 200)

    async def test_sensitive_routes_ask_for_a_recent_password(self):
        for minutes, expected in ((0, 200), (10, 200), (10.1, 403)):
            self.assertEqual(await self.status("POST /senha", session(Step.READY, minutes)), expected)

    async def test_automatic_requests_are_not_activity(self):
        for name, activity in (("GET /situacao", False), ("GET /conta", True)):
            await self.status(name, session(Step.READY))
            self.assertIs(self.reading.await_args.kwargs["activity"], activity)

    async def test_cookie_is_the_only_source_of_the_code(self):
        headers = {"cookie": f"{SESSION_COOKIE}=codigo-ficticio"}
        await self.status("GET /conta", session(Step.READY), headers=headers)
        self.assertEqual(self.reading.await_args.args[2], "codigo-ficticio")
        await self.status("GET /conta", session(Step.READY), params={"token": "x"}, headers={"authorization": "x"})
        self.assertEqual(self.reading.await_args.args[2], "")

    async def test_refusal_does_not_delete_the_cookie(self):
        """Uma consulta que saiu com o código antigo apagaria o novo, recebido enquanto isso."""
        self.reading.return_value = session(Step.NONE)
        response = await self.http.get("/conta", headers={"cookie": f"{SESSION_COOKIE}=antigo"})
        self.assertEqual(response.status_code, 401)
        self.assertNotIn("set-cookie", response.headers)

    async def test_without_a_database_nothing_is_granted(self):
        install_database(self.app)  # o tratamento de erros da aplicação real; deixa o banco vazio
        unavailable = "GET /conta", "GET /loja/pedidos/{numero}", "POST /sair"
        for name, expected in (*((name, 503) for name in unavailable), ("GET /aberta", 200)):
            self.assertEqual(await self.status(name, session(Step.READY)), expected)
        self.reading.assert_not_awaited()

    async def test_route_created_after_the_check_is_refused(self):
        self.app.add_api_route("/tarde", self.answer)
        self.assertEqual(await self.status("GET /tarde", session(Step.READY)), 403)

    async def test_malformed_code_does_not_reach_the_database(self):
        for code in ("", "x", "a" * 44, "a" * 42 + "é"):
            self.assertIs((await read_session(None, SETTINGS, code)).step, Step.NONE)


class IdentityTests(unittest.TestCase):
    def test_only_a_complete_session_becomes_an_identity(self):
        for step in Step:
            with self.subTest(step=step):
                if step is Step.READY:
                    self.assertEqual(session(step).identity().company_id, COMPANY)
                    continue
                with self.assertRaises(SessionIncomplete):
                    session(step).identity()
        with self.assertRaises(SessionIncomplete):
            CurrentSession(Step.READY, user_id=PERSON).identity()  # sem empresa, mesmo que diga estar pronta


class CookieTests(unittest.IsolatedAsyncioTestCase):
    """Os mesmos textos foram conferidos no Chrome em http://bling-ai.localhost:8000 (docs/SESSIONS.md)."""

    def header(self, change) -> str:
        response = Response()
        change(response)
        return response.headers["set-cookie"]

    def test_attributes(self):
        created = self.header(lambda response: set_session_cookie(response, "codigo"))
        self.assertEqual(created, "__Host-sessao=codigo; HttpOnly; Path=/; SameSite=lax; Secure")
        removed = self.header(clear_session_cookie)
        self.assertRegex(removed, r'^__Host-sessao=""; expires=.*; HttpOnly; Max-Age=0; Path=/; SameSite=lax; Secure$')

    async def test_actions_with_a_session_must_prove_where_they_come_from(self):
        cookie, own = {"cookie": f"{SESSION_COOKIE}=x"}, {"origin": "http://127.0.0.1:8000"}
        cases = (
            ({}, True),  # sem sessão, como o PowerShell
            (own, True),
            ({"origin": "https://127.0.0.1:8000"}, False),  # outro esquema
            ({"origin": "http://127.0.0.1:9000"}, False),  # outra porta
            (cookie, False),
            (cookie | own, True),
            (cookie | {"sec-fetch-site": "same-origin"}, True),
            (cookie | own | {"sec-fetch-site": "same-site"}, False),
            (cookie | {"sec-fetch-site": "same-site"}, False),
            (cookie | {"sec-fetch-site": "cross-site"}, False),
            (cookie | {"sec-fetch-site": "none"}, False),
        )
        transport = httpx.ASGITransport(app=real_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as http:
            for headers, accepted in cases:
                with self.subTest(headers=headers):
                    response = await http.post("/chat", headers=headers, json={"mensagem": " "})
                    # 422: passou pela origem e parou na mensagem vazia.
                    self.assertEqual(response.status_code, 422 if accepted else 403)
            # O retorno do Bling é uma leitura, vem de outro site e chega sem o cookie.
            for headers in ({}, cookie):
                response = await http.get("/auth/bling/callback", headers=headers | {"sec-fetch-site": "cross-site"})
                self.assertEqual(response.status_code, 400)


class NotYetProtectedTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_routes_do_not_ask_for_a_session_yet(self):
        """Quando a 4.2.2 ligar a conferência, este teste falha: troque-o pelo contrário."""
        self.assertEqual(real_app.router.dependencies, [])
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=real_app), base_url="http://127.0.0.1:8000"
        ) as http:
            self.assertEqual((await http.get("/auth/bling/status")).status_code, 200)


if __name__ == "__main__":
    unittest.main()
