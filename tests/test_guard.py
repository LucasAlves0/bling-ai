"""A conferência da sessão nas rotas e o cookie.

`GuardTests` usa uma aplicação só destes testes, com uma rota de cada tipo. `RealRoutesTests` confere as
da aplicação. A leitura da sessão é simulada; com o banco, em tests/integration/test_session_routes.py.
"""

import dataclasses
import re
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from app_support import BASE, COMPANY, SETTINGS, access_of, client, present_context, session, sign_in
from app_support import app as real_app
from fastapi import APIRouter, Depends, FastAPI, Request
from isolation import block_external_access
from starlette.responses import Response

from app.access.permissions import Access, Permission, Role
from app.access.sessions import CurrentSession, SessionIncomplete, Step, read_session
from app.database.engine import install_database
from app.http_security import CONTEXT_HEADER, SESSION_COOKIE, install_http_security
from app.route_rules import RULES as REAL_RULES
from app.route_rules import RouteAccess, Rule, check_routes
from app.routers import guard
from app.routers.guard import (
    AccessRefused,
    Reason,
    SessionGuard,
    clear_session_cookie,
    explain_refusal,
    guard_every_route,
    set_session_cookie,
)

block_external_access()

LIVE = Step.EMAIL, Step.SECOND_FACTOR, Step.ENROLLMENT, Step.COMPANY, Step.READY
DEAD = Step.NONE, Step.ENDED, Step.EXPIRED
RULES = {
    "GET /aberta": Rule(RouteAccess.PUBLIC, "Teste"),
    "GET /dev": Rule(RouteAccess.DEVELOPMENT, "Teste"),
    "POST /sair": Rule(RouteAccess.LEAVING, "Teste"),
    "GET /entrada": Rule(RouteAccess.ANY_SESSION, "Teste", steps=frozenset(LIVE), without_context="Teste"),
    "POST /email": Rule(RouteAccess.ANY_SESSION, "Teste", steps=frozenset({Step.EMAIL})),
    "GET /conta": Rule(RouteAccess.READY, "Teste"),
    "GET /situacao": Rule(RouteAccess.READY, "Teste", activity=False),
    "POST /senha": Rule(RouteAccess.READY, "Teste", recent_password=True),
    "HEAD /existe": Rule(RouteAccess.READY, "Teste"),
    "GET /existe": Rule(RouteAccess.PUBLIC, "Teste"),
    "GET /loja/pedidos/{numero}": Rule(RouteAccess.COMPANY, "Teste", permission=Permission.VIEW_ORDERS),
}


class GuardTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.identified = []
        self.app = app = FastAPI(
            docs_url=None, redoc_url=None, openapi_url=None, dependencies=[Depends(guard_every_route)]
        )
        app.add_exception_handler(AccessRefused, explain_refusal)
        install_http_security(app)
        inner, outer = APIRouter(prefix="/pedidos"), APIRouter(prefix="/loja")
        inner.add_api_route("/{numero}", self.answer)
        outer.include_router(inner)
        app.include_router(outer)
        for name in RULES:
            method, path = name.split()
            if not path.startswith("/loja"):
                app.add_api_route(path, self.answer, methods=[method])
        app.state.guard = SessionGuard(check_routes(app, RULES, {}), SETTINGS)
        app.state.database = SimpleNamespace()
        self.read = patch.object(guard, "read_session", AsyncMock(return_value=session(Step.NONE)))
        self.reading = self.read.start()
        access = patch.object(guard, "current_access", AsyncMock(side_effect=access_of))
        self.access = access.start()
        self.addCleanup(access.stop)
        self.addCleanup(self.read.stop)
        self.http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="https://127.0.0.1",
            event_hooks={"request": [present_context]},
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
                elif rule.steps and step not in rule.steps:
                    expected = 409 if step is Step.READY else 403  # pronta: a etapa já ficou para trás
                elif rule.access in (RouteAccess.READY, RouteAccess.COMPANY) and step is not Step.READY:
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

    async def test_a_page_left_in_another_context_reaches_nothing(self):
        """A sessão é boa e a pessoa pode; quem ficou para trás é a aba."""
        current = session(Step.READY)
        moved = dataclasses.replace(current, epoch=current.epoch + 1)
        protected = [name for name, rule in RULES.items() if rule.needs_session and rule.access != RouteAccess.LEAVING]
        for name in protected:
            ready = current if RULES[name].access is not RouteAccess.ANY_SESSION else session(Step.EMAIL)
            for said in ("", moved.context, ready.context[:-1]):
                with self.subTest(route=name, said=said):
                    expected = 200 if RULES[name].without_context else 409
                    self.assertEqual(await self.status(name, ready, headers={CONTEXT_HEADER: said}), expected)
        self.reading.return_value = current
        answer = await self.http.get("/conta", headers={CONTEXT_HEADER: moved.context})
        self.assertEqual(answer.json()["motivo"], "contexto_mudou")
        self.assertNotIn(current.context, answer.text)

    async def test_an_old_page_is_told_so_before_being_told_about_permissions(self):
        """Uma permissão que falta na empresa nova não é notícia para quem perguntou na antiga."""
        seller = session(role=Role.SELLER)
        self.assertEqual(await self.status("GET /loja/pedidos/{numero}", seller, headers={CONTEXT_HEADER: "x"}), 409)
        self.access.assert_not_awaited()

    async def test_unknown_step_is_no_session(self):
        self.assertIs(Step("etapa_futura"), Step.NONE)
        self.assertEqual(await self.status("GET /conta", session(Step("etapa_futura"))), 401)

    async def test_company_routes_ask_what_the_profile_may_do(self):
        """O perfil vem do banco a cada vez. Gerentes e vendedores só alcançam unidades, e o Bling não as separa."""
        orders = "GET /loja/pedidos/{numero}"
        for role in Role:
            current = session(role=role)
            whole_company = role in (Role.OWNER, Role.ADMIN)
            self.assertEqual(await self.status(orders, current), 200 if whole_company else 403, role)
            self.assertEqual(await self.status("GET /conta", current), 200)

    async def test_what_counts_is_the_access_read_now(self):
        """A sessão diz proprietário, mas o banco, perguntado em seguida, diz outra coisa."""
        orders = "GET /loja/pedidos/{numero}"
        self.access.side_effect = None
        self.access.return_value = Access(uuid.uuid4(), COMPANY, Role.SELLER)
        self.assertEqual(await self.status(orders, session()), 403)
        self.access.return_value = None
        self.assertEqual(await self.status(orders, session()), 401)

    async def test_refusals_tell_the_page_what_to_do(self):
        cases = (
            ("GET /conta", session(Step.NONE), 401, Reason.NO_SESSION),
            ("GET /conta", session(Step.EXPIRED), 401, Reason.EXPIRED),
            ("GET /conta", session(Step.ENDED), 401, Reason.ENDED),
            ("GET /conta", session(Step.COMPANY), 403, Reason.COMPANY),
            ("GET /conta", session(Step.SECOND_FACTOR), 403, Reason.FACTOR),
            ("GET /conta", session(Step.ENROLLMENT), 403, Reason.ENROLLMENT),
            ("POST /senha", session(minutes=11), 403, Reason.PASSWORD),
            ("GET /loja/pedidos/{numero}", session(role=Role.SELLER), 403, Reason.NOT_ALLOWED),
        )
        for name, current, status_code, reason in cases:
            self.reading.return_value = current
            method, path = name.split()
            response = await self.http.request(method, path.replace("{numero}", "7"))
            body = response.json()
            self.assertEqual((response.status_code, body["motivo"]), (status_code, reason))
            self.assertEqual(set(body), {"detail", "motivo"})

    async def test_sensitive_routes_ask_for_a_recent_password(self):
        for minutes, expected in ((0, 200), (10, 200), (10.1, 403)):
            self.assertEqual(await self.status("POST /senha", session(minutes=minutes)), expected)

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
            CurrentSession(Step.READY, user_id=uuid.uuid4()).identity()  # sem empresa, mesmo que diga estar pronta


class ContextTests(unittest.TestCase):
    def test_every_change_is_another_context_and_none_tells_the_session(self):
        base = session(Step.READY)
        others = [
            dataclasses.replace(base, epoch=base.epoch + 1),
            dataclasses.replace(base, company_id=uuid.uuid4()),
            dataclasses.replace(base, user_id=uuid.uuid4()),
            dataclasses.replace(base, session_id=uuid.uuid4()),
        ]
        self.assertEqual(len({base.context, *(one.context for one in others)}), 5)
        self.assertEqual(base.context, dataclasses.replace(base).context)
        for known in (base.session_id, base.user_id, base.company_id):
            self.assertNotIn(known.hex[:8], base.context)
        self.assertEqual(CurrentSession(Step.NONE).context, "")

    def test_the_routes_that_do_not_ask_for_it_are_these(self):
        """Uma exceção nova precisa ser pensada: sem o contexto, uma aba parada age na empresa em que outra entrou."""
        free = {name for name, rule in REAL_RULES.items() if rule.without_context}
        self.assertEqual(
            free,
            {
                "GET /sessao",
                "GET /anexos/{id_anexo}/conteudo",
                "POST /sugestoes/navegador/{id_aviso}/recebimento",
            },
        )

    def test_only_a_route_that_reads_the_session_can_be_an_exception(self):
        for access in (RouteAccess.PUBLIC, RouteAccess.LEAVING):
            with self.assertRaises(ValueError):
                Rule(access, "Teste", without_context="Teste")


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
        sign_in(self)
        cookie, own = {"cookie": f"{SESSION_COOKIE}=x"}, {"origin": BASE}
        cases = (
            ({}, True),  # sem sessão, como o PowerShell
            (own, True),
            ({"origin": BASE.replace("http:", "https:")}, False),  # outro esquema
            ({"origin": BASE.replace("8000", "9000")}, False),  # outra porta
            (cookie, False),
            (cookie | own, True),
            (cookie | {"sec-fetch-site": "same-origin"}, True),
            (cookie | own | {"sec-fetch-site": "same-site"}, False),
            (cookie | {"sec-fetch-site": "same-site"}, False),
            (cookie | {"sec-fetch-site": "cross-site"}, False),
            (cookie | {"sec-fetch-site": "none"}, False),
        )
        async with client() as http:
            for headers, accepted in cases:
                with self.subTest(headers=headers):
                    response = await http.post("/chat", headers=headers, json={"mensagem": " "})
                    # 422: passou pela origem e parou na mensagem vazia.
                    self.assertEqual(response.status_code, 422 if accepted else 403)
            # O retorno do Bling é uma leitura, vem de outro site e chega sem o cookie.
            for headers in ({}, cookie):
                response = await http.get("/auth/bling/callback", headers=headers | {"sec-fetch-site": "cross-site"})
                self.assertEqual(response.status_code, 400)


PRIVATE_ROUTES = 161
SOMEONE = str(uuid.uuid4())


class RealRoutesTests(unittest.IsolatedAsyncioTestCase):
    """Toda rota da aplicação, com cada tipo de sessão. Sem escrever de novo quem pode: vem da tabela."""

    async def asyncSetUp(self) -> None:
        self.http = client()
        self.addAsyncCleanup(self.http.aclose)

    def routes(self, *kinds: RouteAccess) -> list[list[str]]:
        some = {"{id_pedido}": "1001"}  # os outros são UUID
        found = [
            re.sub(r"{\w+}", lambda part: some.get(part[0], SOMEONE), name).split()
            for name, rule in REAL_RULES.items()
            if rule.access in kinds
        ]
        self.assertTrue(found)
        return found

    async def refused(self, routes, status_code: int, reason: Reason) -> None:
        for method, path in routes:
            with self.subTest(route=f"{method} {path}"):
                response = await self.http.request(method, path)
                self.assertEqual((response.status_code, response.json()["motivo"]), (status_code, reason))

    async def test_nothing_private_answers_without_a_session(self):
        reading = sign_in(self, session(Step.NONE))
        private = self.routes(RouteAccess.COMPANY, RouteAccess.ANY_SESSION, RouteAccess.READY)
        self.assertEqual(len(private), PRIVATE_ROUTES)
        for step, reason in (
            (Step.NONE, "sem_sessao"),
            (Step.EXPIRED, "sessao_vencida"),
            (Step.ENDED, "sessao_encerrada"),
        ):
            reading.return_value = session(step)
            await self.refused(private, 401, reason)

    async def test_malformed_body_reveals_nothing_without_a_session(self):
        """O FastAPI interpreta o corpo antes das dependências: a recusa pode ser 422, mas a rota não executa."""
        sign_in(self, session(Step.NONE))
        with patch("app.routers.chat.propose_query") as model:
            for body, expected in (("{", 422), ("{}", 401), ('{"mensagem": ""}', 401)):
                answer = await self.http.post("/chat", content=body, headers={"content-type": "application/json"})
                self.assertEqual(answer.status_code, expected, body)
        self.assertEqual(model.mock_calls, [])

    async def test_matrix_on_every_company_route(self):
        """Repetida por extenso: a tabela de permissões não pode ser a única a dizer o que está certo."""
        bling = {f"/auth/bling/{name}" for name in ("connect", "cancel", "disconnect", "status", "tools")}
        bling |= {"/integracoes", "/integracoes/bling/verificacao"}
        orders = {"/pedidos/vendas", *(f"/pedidos/vendas/{name}" for name in ("situacoes", "1001", "total"))}
        orders |= {"/pedidos/vendas/comparacao", "/pedidos/vendas/periodos"}
        reading = sign_in(self, session(Step.COMPANY))
        business = self.routes(RouteAccess.COMPANY)
        team = {path for _, path in business if path.startswith("/equipe/")}
        rules = {path for _, path in business if path.startswith("/regras")}
        # Cada pessoa alcança o estoque das próprias unidades; quais são, quem decide é o banco.
        products = {"/produtos", "/produtos/situacao"}
        self.assertEqual(len(rules), 6)
        # As vendas acompanhadas, também: a regra está na leitura da tabela. Todas dependem do banco.
        sales = {"/operacoes", "/operacoes/atualizacoes", f"/operacoes/{SOMEONE}/conferencia"}
        # Só com a curadoria, que ninguém além do proprietário tem pelo perfil.
        curating = {path for _, path in business if path.startswith(("/sugestoes/regras", "/aprendizado"))}
        self.assertEqual(len(curating), 14)
        # A base técnica é de quem usa o assistente. Decidir, exportar e ver candidatos, só com a curadoria.
        entries = "/base-tecnica/contribuicoes"
        technical = {"/base-tecnica", "/base-tecnica/busca", "/base-tecnica/consulta", entries}
        technical |= {f"{entries}/{SOMEONE}/{path}" for path in ("correcao", "retirada")}
        curating |= {"/base-tecnica/candidatos", f"{entries}/exportacao", f"{entries}/{SOMEONE}/decisao"}
        # Ler a biblioteca da loja também. Pôr, trocar e retirar um documento, só com a curadoria.
        shelf = "/base-tecnica/biblioteca"
        technical |= {shelf, f"{shelf}/busca", f"{shelf}/{SOMEONE}"}
        curating |= {f"{shelf}/{SOMEONE}/versao", f"{shelf}/{SOMEONE}/retirada"}
        # Qualquer um sabe se a avaliação está ligada. Ligar é só do proprietário, e os números, de quem administra.
        settings = {"/operacoes/inatividade", "/sugestoes/modo", "/assistente/desligamento"}
        settings |= {"/painel/controles/avisos/desligamento"}
        assistant = {"/assistente/configuracao", "/assistente/consumo", "/assistente/pesquisa"}
        assistant |= {"/painel/uso", "/painel/uso/aviso"}
        # As regras de alerta e a ligação deles também são só do proprietário.
        alert_rules = ("/regras", "/regras/simulacao", "/regras/ativacao", "/ligacao")
        alert_rules += (f"/regras/{SOMEONE}/pausa", f"/regras/{SOMEONE}/arquivamento")
        assistant |= {f"/painel/alertas{path}" for path in alert_rules}
        numbers = {"/sugestoes/avaliacao", "/painel/saude", "/painel/controles"}
        # A caixa é da própria pessoa: o perfil não muda o que ela alcança, e a sessão diz qual é o computador.
        inbox = {f"/sugestoes{path}" for path in ("", "/vistas", "/pausa", "/navegador", "/navegador/desligamento")}
        inbox |= {f"/sugestoes/navegador/{SOMEONE}/recebimento", f"/sugestoes/{SOMEONE}/resposta"}
        results = {"/sugestoes/resultados", "/painel/visao", "/painel/alertas", "/painel/alertas/vistos"}
        # As conversas também são só da própria pessoa, em qualquer perfil. Quem garante é o banco.
        talks = {path for _, path in business if path.startswith(("/conversa", "/memoria", "/anexos"))} | {
            "/assistente/modelos"
        }
        self.assertEqual(
            {path for _, path in business},
            bling
            | orders
            | team
            | rules
            | products
            | sales
            | curating
            | settings
            | assistant
            | numbers
            | inbox
            | results
            | talks
            | technical
            | {"/chat"},
        )
        self.assertEqual(len([path for _, path in business if path in team]), 24)
        only_owner = "/equipe/unidades", "/equipe/vinculos/lojas", "/equipe/vinculos/depositos"
        units = [route for route in business if route[0] == "POST" and route[1].startswith(only_owner)]
        self.assertEqual(len(units), 7)
        changing = [route for route in business if route[0] == "POST" and route[1] in rules]
        self.assertEqual(len(changing), 5)
        changing += [["POST", path] for path in sorted(settings)]
        changing += [route for route in business if route[1] in curating | assistant]
        await self.refused(business, 403, "escolher_empresa")
        for role in (Role.MANAGER, Role.SELLER):
            reading.return_value = session(role=role)
            seen = (
                products | sales | inbox | talks | technical | {"/chat"} | (results if role is Role.MANAGER else set())
            )
            closed = [route for route in business if route[1] not in seen and route != ["GET", "/sugestoes/modo"]]
            await self.refused(closed, 403, "sem_permissao")
        reading.return_value = session(role=Role.ADMIN)
        await self.refused(units + changing, 403, "sem_permissao")
        for role in (Role.OWNER, Role.ADMIN):
            reading.return_value = session(role=role)
            for method, path in business:
                # Os outros fazem algo, e têm testes próprios.
                if (
                    path
                    not in team
                    | rules
                    | sales
                    | curating
                    | settings
                    | assistant
                    | numbers
                    | inbox
                    | results
                    | talks
                    | technical
                    | {
                        "/auth/bling/connect",
                        "/chat",
                    }
                ):
                    answer = await self.http.request(method, path)
                    self.assertNotIn(answer.status_code, (401, 403), path)

    async def test_an_unfinished_entrance_only_reaches_its_own_step(self):
        reading = sign_in(self)
        everything = self.routes(RouteAccess.COMPANY, RouteAccess.ANY_SESSION, RouteAccess.READY)
        for step, reason, own in (
            (Step.EMAIL, "confirmar_email", {"/email/envio", "/email/confirmacao"}),
            (Step.SECOND_FACTOR, "segundo_fator", {"/fator"}),
            (Step.ENROLLMENT, "cadastrar_fator", {"/fator/cadastro", "/fator/ativacao", "/confirmacao"}),
        ):
            with self.subTest(step=step):
                reading.return_value = session(step)
                allowed = {"/sessao", *(f"/sessao{path}" for path in own)}
                others = {tuple(route) for route in everything if route[1] not in allowed}
                self.assertEqual(len(others), PRIVATE_ROUTES - len(allowed))
                await self.refused(others, 403, reason)

    async def test_nothing_answers_when_the_sessions_cannot_be_read(self):
        self.assertIsNone(real_app.state.database)
        for method, path in self.routes(
            RouteAccess.COMPANY, RouteAccess.ANY_SESSION, RouteAccess.READY, RouteAccess.LEAVING
        ):
            self.assertEqual((await self.http.request(method, path)).status_code, 503, path)


if __name__ == "__main__":
    unittest.main()
