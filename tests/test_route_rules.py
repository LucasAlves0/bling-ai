"""Toda rota precisa de uma classificação, seja qual for a forma de criá-la."""

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from app_support import SETTINGS, app
from fastapi import APIRouter, FastAPI
from fastapi.staticfiles import StaticFiles
from isolation import block_external_access
from starlette.responses import PlainTextResponse

from app.access.permissions import Permission
from app.access.sessions import Step
from app.application import create_app
from app.config import BlingSettings
from app.route_rules import MOUNTS, RULES, RouteAccess, RoutesNotClassified, Rule, check_routes
from app.web import STATIC_DIR

block_external_access()

ROOT = Path(__file__).parents[1]
# Repetido por extenso de propósito: mudar a classe de uma rota precisa ser uma decisão, e não um descuido.
COMPANY = {
    "POST /auth/bling/connect": Permission.MANAGE_BLING,
    "POST /auth/bling/cancel": Permission.MANAGE_BLING,
    "POST /auth/bling/disconnect": Permission.MANAGE_BLING,
    "GET /auth/bling/status": Permission.MANAGE_BLING,
    "GET /auth/bling/tools": Permission.MANAGE_BLING,
    "GET /integracoes": Permission.MANAGE_BLING,
    "POST /integracoes/bling/verificacao": Permission.MANAGE_BLING,
    "GET /regras": Permission.VIEW_REVENUE,
    "POST /regras/rascunho": Permission.MANAGE_RULES,
    "POST /regras/rascunho/descarte": Permission.MANAGE_RULES,
    "POST /regras/rascunho/simulacao": Permission.MANAGE_RULES,
    "POST /regras/rascunho/publicacao": Permission.MANAGE_RULES,
    "POST /regras/{id_versao}/restauracao": Permission.MANAGE_RULES,
    "GET /pedidos/vendas": Permission.VIEW_ORDERS,
    "GET /pedidos/vendas/situacoes": Permission.VIEW_ORDERS,
    "GET /pedidos/vendas/total": Permission.VIEW_REVENUE,
    "GET /pedidos/vendas/{id_pedido}": Permission.VIEW_ORDERS,
    "GET /pedidos/vendas/comparacao": Permission.VIEW_REVENUE,
    "GET /pedidos/vendas/periodos": Permission.VIEW_ORDERS,
    "POST /equipe/vinculos/depositos": Permission.MANAGE_UNITS,
    "POST /equipe/vinculos/depositos/{id_vinculo}/remocao": Permission.MANAGE_UNITS,
    "GET /produtos": Permission.VIEW_STOCK,
    "GET /produtos/situacao": Permission.VIEW_STOCK,
    "GET /operacoes": Permission.VIEW_OPERATIONS,
    "POST /operacoes/inatividade": Permission.MANAGE_RULES,
    "POST /operacoes/{id_venda}/conferencia": Permission.VIEW_OPERATIONS,
    "GET /operacoes/atualizacoes": Permission.VIEW_OPERATIONS,
    "GET /base-tecnica": Permission.USE_CHAT,
    "GET /base-tecnica/busca": Permission.USE_CHAT,
    "POST /base-tecnica/consulta": Permission.USE_CHAT,
    "GET /base-tecnica/contribuicoes": Permission.USE_CHAT,
    "POST /base-tecnica/contribuicoes": Permission.USE_CHAT,
    "POST /base-tecnica/contribuicoes/{id_contribuicao}/correcao": Permission.USE_CHAT,
    "POST /base-tecnica/contribuicoes/{id_contribuicao}/retirada": Permission.USE_CHAT,
    "GET /base-tecnica/candidatos": Permission.CURATE,
    "GET /base-tecnica/biblioteca": Permission.USE_CHAT,
    "GET /base-tecnica/biblioteca/busca": Permission.USE_CHAT,
    "GET /base-tecnica/biblioteca/{id_documento}": Permission.USE_CHAT,
    "POST /base-tecnica/biblioteca": Permission.CURATE,
    "POST /base-tecnica/biblioteca/{id_documento}/versao": Permission.CURATE,
    "POST /base-tecnica/biblioteca/{id_documento}/retirada": Permission.CURATE,
    "POST /base-tecnica/contribuicoes/exportacao": Permission.CURATE,
    "POST /base-tecnica/contribuicoes/{id_contribuicao}/decisao": Permission.CURATE,
    "GET /aprendizado": Permission.CURATE,
    "POST /aprendizado/analises": Permission.CURATE,
    "GET /aprendizado/analises/{id_analise}": Permission.CURATE,
    "POST /aprendizado/pares/{id_par}/decisao": Permission.CURATE,
    "POST /aprendizado/publicacao": Permission.CURATE,
    "POST /aprendizado/publicacao/restauracao": Permission.CURATE,
    "POST /aprendizado/publicacao/reversao": Permission.CURATE,
    "GET /aprendizado/experimento": Permission.CURATE,
    "GET /sugestoes/regras": Permission.CURATE,
    "GET /sugestoes/regras/{id_regra}/versoes": Permission.CURATE,
    "POST /sugestoes/regras": Permission.CURATE,
    "POST /sugestoes/regras/simulacao": Permission.CURATE,
    "POST /sugestoes/regras/{id_regra}/publicacao": Permission.CURATE,
    "POST /sugestoes/regras/{id_regra}/pausa": Permission.CURATE,
    "POST /sugestoes/regras/{id_regra}/arquivamento": Permission.CURATE,
    "GET /sugestoes/modo": Permission.RECEIVE_RECOMMENDATIONS,
    "POST /sugestoes/modo": Permission.MANAGE_RULES,
    "GET /sugestoes/avaliacao": Permission.VIEW_AUDIT,
    "GET /sugestoes": Permission.RECEIVE_RECOMMENDATIONS,
    "POST /sugestoes/vistas": Permission.RECEIVE_RECOMMENDATIONS,
    "POST /sugestoes/pausa": Permission.RECEIVE_RECOMMENDATIONS,
    "POST /sugestoes/navegador": Permission.RECEIVE_RECOMMENDATIONS,
    "POST /sugestoes/navegador/desligamento": Permission.RECEIVE_RECOMMENDATIONS,
    "POST /sugestoes/navegador/{id_aviso}/recebimento": Permission.RECEIVE_RECOMMENDATIONS,
    "GET /sugestoes/resultados": Permission.VIEW_OFFER_RESULTS,
    "POST /sugestoes/{id_sugestao}/resposta": Permission.RECEIVE_RECOMMENDATIONS,
    "GET /conversas": Permission.USE_CHAT,
    "POST /conversas": Permission.USE_CHAT,
    "GET /conversas/{id_conversa}": Permission.USE_CHAT,
    "POST /conversas/{id_conversa}": Permission.USE_CHAT,
    "POST /conversas/{id_conversa}/exclusao": Permission.USE_CHAT,
    "POST /conversas/{id_conversa}/perguntas": Permission.USE_CHAT,
    "POST /conversas/{id_conversa}/perguntas/{id_pergunta}/tentativa": Permission.USE_CHAT,
    "POST /conversas/{id_conversa}/perguntas/{id_pergunta}/versao": Permission.USE_CHAT,
    "POST /conversas/respostas/{id_resposta}/parada": Permission.USE_CHAT,
    "POST /conversas/respostas/{id_resposta}/avaliacao": Permission.USE_CHAT,
    "GET /memoria": Permission.USE_CHAT,
    "POST /memoria/situacao": Permission.USE_CHAT,
    "POST /memoria/itens": Permission.USE_CHAT,
    "POST /memoria/itens/{id_item}": Permission.USE_CHAT,
    "POST /memoria/itens/{id_item}/exclusao": Permission.USE_CHAT,
    "POST /memoria/exclusao": Permission.USE_CHAT,
    "POST /conversa-temporaria": Permission.USE_CHAT,
    "POST /conversa-temporaria/{id_resposta}/parada": Permission.USE_CHAT,
    "GET /assistente/modelos": Permission.USE_CHAT,
    "GET /assistente/configuracao": Permission.MANAGE_ASSISTANT,
    "POST /assistente/configuracao": Permission.MANAGE_ASSISTANT,
    "POST /assistente/desligamento": Permission.MANAGE_ASSISTANT,
    "GET /assistente/consumo": Permission.MANAGE_ASSISTANT,
    "GET /assistente/pesquisa": Permission.MANAGE_ASSISTANT,
    "POST /assistente/pesquisa": Permission.MANAGE_ASSISTANT,
    "POST /conversas/{id_conversa}/anexos": Permission.USE_CHAT,
    "GET /conversas/{id_conversa}/anexos": Permission.USE_CHAT,
    "GET /anexos/{id_anexo}/conteudo": Permission.USE_CHAT,
    "POST /anexos/{id_anexo}/exclusao": Permission.USE_CHAT,
    "POST /anexos/{id_anexo}/dados": Permission.USE_CHAT,
    "GET /painel/visao": Permission.VIEW_OFFER_RESULTS,
    "GET /painel/saude": Permission.VIEW_AUDIT,
    "GET /painel/uso": Permission.MANAGE_ASSISTANT,
    "POST /painel/uso/aviso": Permission.MANAGE_ASSISTANT,
    "GET /painel/alertas": Permission.VIEW_OFFER_RESULTS,
    "POST /painel/alertas/vistos": Permission.VIEW_OFFER_RESULTS,
    "GET /painel/alertas/regras": Permission.MANAGE_RULES,
    "POST /painel/alertas/regras": Permission.MANAGE_RULES,
    "POST /painel/alertas/regras/simulacao": Permission.MANAGE_RULES,
    "POST /painel/alertas/regras/ativacao": Permission.MANAGE_RULES,
    "POST /painel/alertas/regras/{id_regra}/pausa": Permission.MANAGE_RULES,
    "POST /painel/alertas/regras/{id_regra}/arquivamento": Permission.MANAGE_RULES,
    "POST /painel/alertas/ligacao": Permission.MANAGE_RULES,
    "GET /painel/controles": Permission.VIEW_AUDIT,
    "POST /painel/controles/avisos/desligamento": Permission.MANAGE_UNITS,
    "POST /chat": Permission.USE_CHAT,
    "POST /equipe/pessoas/consulta": Permission.MANAGE_PEOPLE,
    "GET /equipe/pessoas/{id_pessoa}": Permission.MANAGE_PEOPLE,
    "POST /equipe/pessoas/{id_pessoa}/acesso": Permission.MANAGE_PEOPLE,
    "POST /equipe/pessoas/{id_pessoa}/desligamento": Permission.MANAGE_PEOPLE,
    "POST /equipe/pessoas/{id_pessoa}/sessoes/encerramento": Permission.MANAGE_PEOPLE,
    "GET /equipe/convites": Permission.MANAGE_PEOPLE,
    "POST /equipe/convites": Permission.MANAGE_PEOPLE,
    "POST /equipe/convites/{id_convite}/reenvio": Permission.MANAGE_PEOPLE,
    "POST /equipe/convites/{id_convite}/cancelamento": Permission.MANAGE_PEOPLE,
    "GET /equipe/unidades": Permission.MANAGE_PEOPLE,
    "POST /equipe/unidades": Permission.MANAGE_UNITS,
    "POST /equipe/unidades/{id_unidade}/nome": Permission.MANAGE_UNITS,
    "POST /equipe/unidades/{id_unidade}/desativacao": Permission.MANAGE_UNITS,
    "GET /equipe/auditoria": Permission.VIEW_AUDIT,
    "GET /equipe/vinculos": Permission.MANAGE_PEOPLE,
    "POST /equipe/vinculos/lojas": Permission.MANAGE_UNITS,
    "POST /equipe/vinculos/lojas/{id_vinculo}/remocao": Permission.MANAGE_UNITS,
    "POST /equipe/vinculos/pessoas": Permission.MANAGE_PEOPLE,
    "POST /equipe/vinculos/pessoas/{id_vinculo}/remocao": Permission.MANAGE_PEOPLE,
    "GET /equipe/computadores": Permission.MANAGE_PEOPLE,
    "POST /equipe/computadores/{id_computador}/autorizacao": Permission.MANAGE_PEOPLE,
    "POST /equipe/computadores/{id_computador}/remocao": Permission.MANAGE_PEOPLE,
}
PUBLIC = {
    "GET /",
    "GET /convite",
    "GET /confirmar-email",
    "GET /novo-email",
    "GET /redefinir-senha",
    "POST /senha/recuperacao",
    "POST /senha/consulta",
    "POST /senha/redefinicao",
    "GET /health",
    "GET /ready",
    "POST /convites/consulta",
    "POST /convites/aceite",
    "GET /auth/bling/callback",
    "POST /sessao",
}
INSIDE = {Step.COMPANY, Step.READY}
# Em quais etapas da entrada cada rota serve. Uma etapa nova não ganha nenhuma sem passar por aqui.
ENTRANCE = {
    "GET /sessao": {Step.EMAIL, Step.SECOND_FACTOR, Step.ENROLLMENT, *INSIDE},
    "POST /sessao/email/envio": {Step.EMAIL},
    "POST /sessao/email/confirmacao": {Step.EMAIL},
    "POST /sessao/empresa": INSIDE,
    "POST /sessao/confirmacao": {Step.ENROLLMENT, *INSIDE},
    "POST /sessao/senha": INSIDE,
    "POST /sessao/fator": {Step.SECOND_FACTOR},
    "POST /sessao/fator/cadastro": {Step.ENROLLMENT, Step.READY},
    "POST /sessao/fator/ativacao": {Step.ENROLLMENT, Step.READY},
    "POST /sessao/fator/codigos/guardados": INSIDE,
}
OWN_ACCOUNT = {
    "POST /sessao/nome",
    "POST /sessao/preferencias",
    "POST /sessao/apelido",
    "POST /sessao/computador",
    "POST /sessao/computador/pedido",
    "POST /sessao/computador/remocao",
    "POST /sessao/fator/codigos",
    "POST /sessao/fator/remocao",
    "GET /sessao/abertas",
    "POST /sessao/abertas/{id_sessao}/encerramento",
    "GET /sessao/novo-email",
    "POST /sessao/novo-email",
    "POST /sessao/novo-email/confirmacao",
    "POST /sessao/novo-email/cancelamento",
}
# O que amplia, retira ou expõe um acesso. Encerrar sessões e cancelar um convite só contêm um problema: não esperam.
WITH_PASSWORD = {
    "POST /painel/controles/avisos/desligamento",
    "POST /assistente/configuracao",
    "POST /assistente/pesquisa",
    "POST /equipe/vinculos/depositos/{id_vinculo}/remocao",
    "POST /equipe/vinculos/depositos",
    "POST /regras/rascunho/publicacao",
    "POST /auth/bling/disconnect",
    "POST /equipe/vinculos/lojas",
    "POST /equipe/vinculos/lojas/{id_vinculo}/remocao",
    "POST /equipe/vinculos/pessoas",
    "POST /equipe/vinculos/pessoas/{id_vinculo}/remocao",
    "POST /equipe/computadores/{id_computador}/autorizacao",
    "POST /sessao/fator/cadastro",
    "POST /sessao/fator/codigos",
    "POST /sessao/fator/remocao",
    "POST /sessao/novo-email",
    "POST /equipe/pessoas/{id_pessoa}/acesso",
    "POST /equipe/pessoas/{id_pessoa}/desligamento",
    "POST /equipe/convites",
    "POST /equipe/convites/{id_convite}/reenvio",
    "POST /equipe/unidades",
    "POST /equipe/unidades/{id_unidade}/nome",
    "POST /equipe/unidades/{id_unidade}/desativacao",
}
LEAVING = {"POST /sessao/saida", "POST /sessao/saida-geral"}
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
        self.assertEqual((len(RULES), len(MOUNTS)), (182, 1))
        # As quatro páginas da documentação também respondem a HEAD, sem que ninguém o tenha pedido.
        self.assertEqual(len(check_routes(app)), 182 + 4)

    def test_documentation_does_not_exist_in_production(self):
        address = "https://loja.example"
        production = create_app(
            SETTINGS.model_copy(update={"environment": "production", "public_url": address}),
            BlingSettings(_env_file=None, callback_url=f"{address}/auth/bling/callback"),
        )
        with self.assertRaises(RoutesNotClassified) as caught:
            check_routes(production)
        self.assertEqual(
            caught.exception.problems, [f"{name}: classificada, mas não existe" for name in sorted(DEVELOPMENT)]
        )

    def test_each_route_has_the_approved_class(self):
        found = {access: {name for name, rule in RULES.items() if rule.access is access} for access in RouteAccess}
        self.assertEqual(
            found,
            {
                RouteAccess.PUBLIC: PUBLIC,
                RouteAccess.SIGNED: {"POST /eventos/bling/{origem}"},
                RouteAccess.COMPANY: set(COMPANY),
                RouteAccess.DEVELOPMENT: DEVELOPMENT,
                RouteAccess.LEAVING: LEAVING,
                RouteAccess.ANY_SESSION: ENTRANCE.keys(),
                RouteAccess.READY: OWN_ACCOUNT,
            },
        )

    def test_each_route_of_the_entrance_says_in_which_steps_it_serves(self):
        self.assertEqual({name: rule.steps for name, rule in RULES.items() if rule.steps}, ENTRANCE)
        for access, steps in (
            (RouteAccess.ANY_SESSION, ()),
            (RouteAccess.READY, (Step.READY,)),
            (RouteAccess.ANY_SESSION, (Step.EMAIL, Step.EXPIRED)),
        ):
            with self.subTest(steps=steps), self.assertRaisesRegex(ValueError, "etapa"):
                Rule(access, "Teste", steps=frozenset(steps))

    def test_changing_an_access_needs_a_recent_password(self):
        recent = {name for name, rule in RULES.items() if rule.recent_password}
        self.assertEqual(recent, WITH_PASSWORD)

    def test_what_the_page_calls_alone_does_not_count_as_activity(self):
        automatic = {name for name, rule in RULES.items() if not rule.activity}
        # Digitar a senha não é automático: abre outra sessão, e um erro não pode dar mais tempo a esta.
        confirming = {"POST /sessao/confirmacao", "POST /sessao/senha"}
        self.assertEqual(
            automatic,
            {
                "GET /auth/bling/status",
                "GET /integracoes",
                "GET /pedidos/vendas/situacoes",
                "GET /painel/alertas",
                "GET /operacoes/atualizacoes",
                "GET /pedidos/vendas/periodos",
                "GET /assistente/modelos",
                "GET /conversas/{id_conversa}/anexos",
                "GET /sessao",
                "POST /sessao/computador",
                "GET /sugestoes",
                "POST /sugestoes/vistas",
                "POST /sugestoes/navegador/{id_aviso}/recebimento",
            }
            | confirming,
        )
        page = "".join(path.read_text(encoding="utf-8") for path in STATIC_DIR.glob("*.js"))
        for name in automatic - confirming:  # se a página mudar de rota, a lista acima precisa ser revista
            for part in re.split(r"\{\w+\}", name.split(" ")[1]):
                self.assertIn(part, page)

    def test_rules_need_a_reason_and_a_meaning(self):
        with self.assertRaisesRegex(ValueError, "motivo"):
            Rule(RouteAccess.PUBLIC, " ")
        for access in (RouteAccess.PUBLIC, RouteAccess.LEAVING):  # sair não pode depender da senha
            with self.assertRaisesRegex(ValueError, "sessão"):
                Rule(access, "Teste", recent_password=True)


class StartupTests(unittest.TestCase):
    def test_application_does_not_start_with_an_unclassified_route(self):
        """Em outro processo, como o Uvicorn faria, em uma pasta sem .env."""
        program = "import app.route_rules as r; r.RULES.pop('POST /chat'); import app.main"
        kept = {
            k: v
            for k, v in os.environ.items()
            if not k.upper().startswith(("POSTGRES_", "OPENAI_", "BLING_", "ACCESS_", "APP_ENV"))
        }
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
        self.assertEqual(len(check_routes(application, dict.fromkeys(names, OPEN), {})), 7)  # e o HEAD da avulsa

    def test_leaving_is_always_an_action(self):
        application, leaving = bare(), Rule(RouteAccess.LEAVING, "Teste")
        application.add_api_route("/sair", answer, methods=["GET", "POST"])
        rules = {"GET /sair": leaving, "POST /sair": leaving}
        self.assertEqual(self.problems(application, rules), ["GET /sair: sair só pode ser POST"])
        application = bare()
        application.add_route("/sair", plain, methods=["POST"])  # não passaria por SessionGuard
        self.assertRegex(self.problems(application, {"POST /sair": leaving})[0], "não teria a sessão conferida")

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

    def test_head_registered_apart_has_its_own_rule(self):
        application = bare()
        application.add_api_route("/x", answer)
        self.assertEqual(len(check_routes(application, {"GET /x": OPEN}, {})), 1)  # o FastAPI não cria HEAD
        application.add_api_route("/x", answer, methods=["HEAD"])
        self.assertEqual(self.problems(application, {"GET /x": OPEN}), ["HEAD /x: sem classificação"])
        routes = check_routes(application, {"GET /x": OPEN, "HEAD /x": READY}, {})
        get, head = application.routes
        self.assertEqual((routes.find(get, "GET"), routes.find(head, "HEAD")), (OPEN, READY))
        self.assertEqual((routes.find(get, "HEAD"), routes.find(head, "GET")), (None, None))

    def test_head_of_the_same_route_follows_get(self):
        explicit, automatic = bare(), bare()
        explicit.add_api_route("/x", answer, methods=["GET", "HEAD"])
        automatic.add_route("/x", plain)
        for application in (explicit, automatic):
            routes = check_routes(application, {"GET /x": OPEN}, {})
            self.assertEqual(
                [routes.find(application.routes[0], m) for m in ("GET", "HEAD", "POST")], [OPEN, OPEN, None]
            )
            self.assertEqual(
                self.problems(application, {"GET /x": OPEN, "HEAD /x": OPEN}),
                ["HEAD /x: é a mesma rota de GET, e não pode ter outra classificação"],
            )

    def test_head_hidden_by_another_route_is_refused(self):
        """O HEAD automático de uma rota pública atenderia no lugar do que pede sessão, e nos dois sentidos."""
        for automatic_first in (True, False):
            application = bare()
            if automatic_first:
                application.add_route("/x", plain)
            application.add_api_route("/x", answer, methods=["HEAD"])
            if not automatic_first:
                application.add_route("/x", plain)
            self.assertEqual(
                self.problems(application, {"GET /x": OPEN, "HEAD /x": READY})[0],
                "HEAD /x: é a mesma rota de GET, e não pode ter outra classificação"
                if automatic_first
                else "HEAD /x: registrada duas vezes, e a primeira esconde a outra",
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
