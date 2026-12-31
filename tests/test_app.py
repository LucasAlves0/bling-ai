"""Contrato público da API, proteções HTTP e isolamento da própria suíte."""

import asyncio
import json
import logging
import unittest
import webbrowser
from unittest.mock import patch

import httpx
import httpx2
import isolation
from app_support import BASE, BLING, COMPANY, app, client, sign_in
from isolation import ExternalAccessBlocked, block_external_access

from app import bling_mcp
from app.application import create_app
from app.config import AccessSettings
from app.http_security import MAX_BODY_BYTES
from app.log_safety import install_access_log_redaction

block_external_access()

# Toda a superfície HTTP da aplicação. Uma rota nova, sobretudo de escrita, precisa entrar aqui.
PUBLIC_API = {
    ("GET", "/health"),
    ("GET", "/ready"),
    ("POST", "/auth/bling/connect"),
    ("POST", "/auth/bling/cancel"),
    ("POST", "/auth/bling/disconnect"),
    ("GET", "/auth/bling/status"),
    ("GET", "/auth/bling/tools"),
    ("GET", "/integracoes"),
    ("POST", "/integracoes/bling/verificacao"),
    ("GET", "/auth/bling/callback"),
    ("GET", "/regras"),
    ("POST", "/regras/rascunho"),
    ("POST", "/regras/rascunho/descarte"),
    ("POST", "/regras/rascunho/simulacao"),
    ("POST", "/regras/rascunho/publicacao"),
    ("POST", "/regras/{id_versao}/restauracao"),
    ("GET", "/pedidos/vendas"),
    ("GET", "/pedidos/vendas/situacoes"),
    ("GET", "/pedidos/vendas/total"),
    ("GET", "/pedidos/vendas/{id_pedido}"),
    ("GET", "/pedidos/vendas/comparacao"),
    ("GET", "/pedidos/vendas/periodos"),
    ("POST", "/equipe/vinculos/depositos"),
    ("POST", "/equipe/vinculos/depositos/{id_vinculo}/remocao"),
    ("GET", "/produtos"),
    ("GET", "/produtos/situacao"),
    ("GET", "/operacoes"),
    ("POST", "/operacoes/inatividade"),
    ("POST", "/operacoes/{id_venda}/conferencia"),
    ("GET", "/operacoes/atualizacoes"),
    ("GET", "/aprendizado"),
    ("POST", "/aprendizado/analises"),
    ("GET", "/aprendizado/analises/{id_analise}"),
    ("POST", "/aprendizado/pares/{id_par}/decisao"),
    ("POST", "/aprendizado/publicacao"),
    ("POST", "/aprendizado/publicacao/restauracao"),
    ("POST", "/aprendizado/publicacao/reversao"),
    ("GET", "/aprendizado/experimento"),
    ("GET", "/base-tecnica"),
    ("GET", "/base-tecnica/busca"),
    ("POST", "/base-tecnica/consulta"),
    ("GET", "/base-tecnica/candidatos"),
    ("GET", "/base-tecnica/biblioteca"),
    ("GET", "/base-tecnica/biblioteca/busca"),
    ("GET", "/base-tecnica/biblioteca/{id_documento}"),
    ("POST", "/base-tecnica/biblioteca"),
    ("POST", "/base-tecnica/biblioteca/{id_documento}/versao"),
    ("POST", "/base-tecnica/biblioteca/{id_documento}/retirada"),
    ("GET", "/base-tecnica/contribuicoes"),
    ("POST", "/base-tecnica/contribuicoes"),
    ("POST", "/base-tecnica/contribuicoes/exportacao"),
    ("POST", "/base-tecnica/contribuicoes/{id_contribuicao}/correcao"),
    ("POST", "/base-tecnica/contribuicoes/{id_contribuicao}/retirada"),
    ("POST", "/base-tecnica/contribuicoes/{id_contribuicao}/decisao"),
    ("GET", "/sugestoes/regras"),
    ("GET", "/sugestoes/regras/{id_regra}/versoes"),
    ("POST", "/sugestoes/regras"),
    ("POST", "/sugestoes/regras/simulacao"),
    ("POST", "/sugestoes/regras/{id_regra}/publicacao"),
    ("POST", "/sugestoes/regras/{id_regra}/pausa"),
    ("POST", "/sugestoes/regras/{id_regra}/arquivamento"),
    ("GET", "/sugestoes/modo"),
    ("POST", "/sugestoes/modo"),
    ("GET", "/sugestoes/avaliacao"),
    ("GET", "/sugestoes"),
    ("POST", "/sugestoes/vistas"),
    ("POST", "/sugestoes/pausa"),
    ("POST", "/sugestoes/navegador"),
    ("POST", "/sugestoes/navegador/desligamento"),
    ("POST", "/sugestoes/navegador/{id_aviso}/recebimento"),
    ("GET", "/sugestoes/resultados"),
    ("POST", "/sugestoes/{id_sugestao}/resposta"),
    ("GET", "/conversas"),
    ("POST", "/conversas"),
    ("GET", "/conversas/{id_conversa}"),
    ("POST", "/conversas/{id_conversa}"),
    ("POST", "/conversas/{id_conversa}/exclusao"),
    ("POST", "/conversas/{id_conversa}/perguntas"),
    ("POST", "/conversas/{id_conversa}/perguntas/{id_pergunta}/tentativa"),
    ("POST", "/conversas/{id_conversa}/perguntas/{id_pergunta}/versao"),
    ("POST", "/conversas/respostas/{id_resposta}/parada"),
    ("POST", "/conversas/respostas/{id_resposta}/avaliacao"),
    ("GET", "/memoria"),
    ("POST", "/memoria/situacao"),
    ("POST", "/memoria/itens"),
    ("POST", "/memoria/itens/{id_item}"),
    ("POST", "/memoria/itens/{id_item}/exclusao"),
    ("POST", "/memoria/exclusao"),
    ("POST", "/conversa-temporaria"),
    ("POST", "/conversa-temporaria/{id_resposta}/parada"),
    ("GET", "/assistente/modelos"),
    ("GET", "/assistente/configuracao"),
    ("POST", "/assistente/configuracao"),
    ("POST", "/assistente/desligamento"),
    ("GET", "/assistente/consumo"),
    ("GET", "/assistente/pesquisa"),
    ("POST", "/assistente/pesquisa"),
    ("POST", "/conversas/{id_conversa}/anexos"),
    ("GET", "/conversas/{id_conversa}/anexos"),
    ("GET", "/anexos/{id_anexo}/conteudo"),
    ("POST", "/anexos/{id_anexo}/exclusao"),
    ("POST", "/anexos/{id_anexo}/dados"),
    ("GET", "/painel/visao"),
    ("GET", "/painel/saude"),
    ("GET", "/painel/uso"),
    ("POST", "/painel/uso/aviso"),
    ("GET", "/painel/alertas"),
    ("POST", "/painel/alertas/vistos"),
    ("GET", "/painel/alertas/regras"),
    ("POST", "/painel/alertas/regras"),
    ("POST", "/painel/alertas/regras/simulacao"),
    ("POST", "/painel/alertas/regras/ativacao"),
    ("POST", "/painel/alertas/regras/{id_regra}/pausa"),
    ("POST", "/painel/alertas/regras/{id_regra}/arquivamento"),
    ("POST", "/painel/alertas/ligacao"),
    ("GET", "/painel/controles"),
    ("POST", "/painel/controles/avisos/desligamento"),
    ("POST", "/chat"),
    ("POST", "/convites/consulta"),
    ("POST", "/convites/aceite"),
    ("POST", "/senha/recuperacao"),
    ("POST", "/senha/consulta"),
    ("POST", "/senha/redefinicao"),
    ("POST", "/sessao"),
    ("GET", "/sessao"),
    ("POST", "/sessao/email/envio"),
    ("POST", "/sessao/email/confirmacao"),
    ("POST", "/sessao/fator"),
    ("POST", "/sessao/fator/cadastro"),
    ("POST", "/sessao/fator/ativacao"),
    ("POST", "/sessao/fator/codigos"),
    ("POST", "/sessao/fator/codigos/guardados"),
    ("POST", "/sessao/fator/remocao"),
    ("POST", "/sessao/empresa"),
    ("POST", "/sessao/confirmacao"),
    ("POST", "/sessao/senha"),
    ("POST", "/sessao/saida"),
    ("POST", "/sessao/saida-geral"),
    ("POST", "/sessao/nome"),
    ("POST", "/sessao/preferencias"),
    ("POST", "/sessao/apelido"),
    ("GET", "/sessao/abertas"),
    ("POST", "/sessao/abertas/{id_sessao}/encerramento"),
    ("GET", "/sessao/novo-email"),
    ("POST", "/sessao/novo-email"),
    ("POST", "/sessao/novo-email/confirmacao"),
    ("POST", "/sessao/novo-email/cancelamento"),
    ("POST", "/equipe/pessoas/consulta"),
    ("GET", "/equipe/pessoas/{id_pessoa}"),
    ("POST", "/equipe/pessoas/{id_pessoa}/acesso"),
    ("POST", "/equipe/pessoas/{id_pessoa}/desligamento"),
    ("POST", "/equipe/pessoas/{id_pessoa}/sessoes/encerramento"),
    ("GET", "/equipe/convites"),
    ("POST", "/equipe/convites"),
    ("POST", "/equipe/convites/{id_convite}/reenvio"),
    ("POST", "/equipe/convites/{id_convite}/cancelamento"),
    ("GET", "/equipe/unidades"),
    ("POST", "/equipe/unidades"),
    ("POST", "/equipe/unidades/{id_unidade}/nome"),
    ("POST", "/equipe/unidades/{id_unidade}/desativacao"),
    ("GET", "/equipe/auditoria"),
    ("GET", "/equipe/vinculos"),
    ("POST", "/equipe/vinculos/lojas"),
    ("POST", "/equipe/vinculos/lojas/{id_vinculo}/remocao"),
    ("POST", "/equipe/vinculos/pessoas"),
    ("POST", "/equipe/vinculos/pessoas/{id_vinculo}/remocao"),
    ("GET", "/equipe/computadores"),
    ("POST", "/equipe/computadores/{id_computador}/autorizacao"),
    ("POST", "/equipe/computadores/{id_computador}/remocao"),
    ("POST", "/sessao/computador"),
    ("POST", "/sessao/computador/pedido"),
    ("POST", "/sessao/computador/remocao"),
}


class AppTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.http = client()
        self.addAsyncCleanup(self.http.aclose)


class PublicContractTests(AppTestCase):
    async def test_health(self):
        response = await self.http.get("/health")
        self.assertEqual((response.status_code, response.json()), (200, {"status": "OK"}))

    async def test_no_route_is_added_or_removed_unnoticed(self):
        paths = (await self.http.get("/openapi.json")).json()["paths"]
        found = {(method.upper(), path) for path, methods in paths.items() for method in methods}
        self.assertEqual(found, PUBLIC_API)

    async def test_bling_is_read_only(self):
        for name in bling_mcp.READ_TOOLS:
            self.assertRegex(name, r"^(list|get)[A-Z]")
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            for path in ("/pedidos/vendas", "/pedidos/vendas/1001"):
                with self.subTest(method=method, path=path):
                    self.assertEqual((await self.http.request(method, path)).status_code, 405)


class HttpSecurityTests(AppTestCase):
    async def test_other_host_names_are_rejected(self):
        for host, status_code in (
            ("bling-ai.localhost:8000", 200),
            ("127.0.0.1:8000", 200),
            ("localhost:8000", 200),
            ("outro.localhost:8000", 400),
            ("externo.example", 400),
            ("127.0.0.1.externo.example", 400),
        ):
            with self.subTest(host=host):
                self.assertEqual((await self.http.get("/health", headers={"host": host})).status_code, status_code)

    async def test_actions_from_other_sites_are_rejected_before_running(self):
        for origin in (
            "https://externo.example",
            "http://bling-ai.localhost:9999",
            "http://127.0.0.1:8000",
            "null",
            "",
        ):
            for path in ("/auth/bling/connect", "/chat", "/convites/consulta", "/convites/aceite", "/sessao"):
                with self.subTest(origin=origin, path=path):
                    response = await self.http.post(path, headers={"origin": origin}, json={"mensagem": "oi"})
                    self.assertEqual(response.status_code, 403)
        self.assertEqual(app.state.bling._local, {})

    async def test_own_page_and_clients_without_origin_are_accepted(self):
        sign_in(self)
        for headers in ({}, {"origin": BASE}, {"origin": BASE, "sec-fetch-site": "same-origin"}):
            with self.subTest(headers=headers):
                # 422: passou pela proteção e parou na validação da mensagem vazia.
                self.assertEqual(
                    (await self.http.post("/chat", headers=headers, json={"mensagem": " "})).status_code, 422
                )

    async def test_other_sites_cannot_start_a_login_even_without_a_session(self):
        """Sem isto, um site poderia deixar a pessoa dentro da conta de outra."""
        for site in ("cross-site", "same-site", "none"):
            for headers in ({"sec-fetch-site": site}, {"sec-fetch-site": site, "origin": BASE}):
                response = await self.http.post("/sessao", headers=headers, json={})
                self.assertEqual(response.status_code, 403, headers)

    async def test_refused_fields_are_not_repeated_in_the_answer(self):
        """A resposta padrão do FastAPI devolve o valor recusado, que pode ser uma senha."""
        sign_in(self)
        secret = "senha-ficticia-secreta"
        wrong = {"tipo": "conta_existente", "codigo": [secret], "senha": {"x": secret}}
        entry = {"email": [secret], "senha": {"x": secret}}
        cases = (("/convites/aceite", wrong), ("/chat", {"mensagem": [secret]}), ("/chat", secret))
        for path, body in (*cases, ("/sessao", entry), ("/sessao/confirmacao", entry), ("/sessao/empresa", secret)):
            with self.subTest(path=path, body=type(body).__name__):
                response = await self.http.post(path, json=body)
                self.assertEqual(response.status_code, 422)
                self.assertNotIn(secret, response.text)
                self.assertEqual(set(response.json()["detail"][0]), {"type", "loc", "msg"})

    async def test_large_requests_are_refused(self):
        sign_in(self)
        limit = MAX_BODY_BYTES
        big = b'{"mensagem": "' + b"x" * limit + b'"}'

        async def in_pieces():
            for start in range(0, len(big), 1000):
                yield big[start : start + 1000]  # sem dizer o tamanho antes

        for content in (big, in_pieces()):
            response = await self.http.post("/chat", content=content, headers={"content-type": "application/json"})
            self.assertEqual((response.status_code, response.json()), (413, {"detail": "Pedido grande demais."}))
        # A maior pergunta aceita pelo chat continua cabendo, mesmo escrita com escapes.
        longest = json.dumps({"mensagem": "🔧" * 1000}).encode()
        self.assertLess(len(longest), limit)

    async def test_body_is_delivered_whole_and_only_as_json(self):
        sign_in(self)

        async def in_pieces():
            for piece in (b'{"mensa', b'gem": ', b'" "}'):
                yield piece

        json_type = {"content-type": "application/json"}
        response = await self.http.post("/chat", content=in_pieces(), headers=json_type)
        self.assertEqual(response.json()["detail"][0]["type"], "string_too_short")  # leu o corpo inteiro
        # Um formulário de outro site só consegue enviar estes tipos, sem pedir permissão ao navegador.
        for kind in ("text/plain", "application/x-www-form-urlencoded"):
            response = await self.http.post(
                "/convites/consulta", content=b'{"codigo":"x"}', headers={"content-type": kind}
            )
            self.assertEqual(response.status_code, 422, kind)

    async def test_people_need_the_database(self):
        for path, body in (
            ("/sessao", {"email": "ana@demo.example", "senha": "x"}),
            ("/sessao/empresa", {"empresa": str(COMPANY)}),
            ("/sessao/saida", {}),
            ("/sessao/saida-geral", {}),
            ("/chat", {"mensagem": "x"}),
            ("/convites/consulta", {"codigo": "x"}),
            ("/convites/aceite", {"codigo": "x", "tipo": "conta_existente", "senha": "x"}),
        ):
            self.assertEqual((await self.http.post(path, json=body)).status_code, 503)

    async def test_only_one_address_has_the_page_and_the_api(self):
        """O cookie pertence a um endereço. Em outro, a pessoa pareceria ter saído."""
        for host in ("127.0.0.1:8000", "localhost:8000", "bling-ai.localhost:9999", "bling-ai.localhost"):
            headers = {"host": host}
            for path in ("/", "/convite", "/docs", "/redoc"):
                response = await self.http.get(path, headers=headers, params={"codigo": "nao-repetir"})
                found = response.status_code, response.headers["location"], response.headers["cache-control"]
                self.assertEqual(found, (307, BASE + path, "no-store"), (host, path))
            for method, path in (("GET", "/sessao"), ("POST", "/sessao"), ("POST", "/"), ("GET", "/static/app.js")):
                response = await self.http.request(method, path, headers=headers)
                self.assertEqual((response.status_code, response.json()["detail"]), (421, f"Use o endereço {BASE}."))
        for path, expected in (("/health", 200), ("/ready", 503), ("/auth/bling/callback", 400)):
            response = await self.http.get(path, headers={"host": "127.0.0.1:8000"})
            self.assertEqual(response.status_code, expected, path)
        response = await self.http.get("/health", headers={"host": "BLING-AI.localhost:8000"})
        self.assertEqual(response.status_code, 200)

    async def test_origin_is_the_configured_address_even_behind_a_tls_proxy(self):
        """O proxy da hospedagem recebe HTTPS e fala HTTP com a API: o esquema do pedido não é o da página."""
        hosted = create_app(AccessSettings(_env_file=None, public_url="https://loja.example"), BLING)
        entry = {"email": "ana@demo.example", "senha": "x"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hosted), base_url="http://loja.example") as http:
            for origin, expected in (("https://loja.example", 503), ("http://loja.example", 403)):
                answer = await http.post("/sessao", json=entry, headers={"origin": origin})
                self.assertEqual(answer.status_code, expected, origin)

    async def test_answers_are_never_stored(self):
        sign_in(self)
        for path in ("/", "/convite", "/auth/bling/status", "/health", "/nada"):
            self.assertEqual((await self.http.get(path)).headers["cache-control"], "no-store", path)
        # Os arquivos públicos podem ser guardados, desde que o navegador confira se mudaram.
        self.assertEqual((await self.http.get("/static/app.js")).headers["cache-control"], "no-cache")

    async def test_callback_still_accepts_the_redirect_from_bling(self):
        response = await self.http.get("/auth/bling/callback", headers={"origin": "https://externo.example"})
        self.assertEqual(response.status_code, 400)  # faltam code e state; não foi barrado pela origem

    async def test_other_sites_get_no_cors_permission(self):
        response = await self.http.get("/health", headers={"origin": "https://externo.example"})
        self.assertNotIn("access-control-allow-origin", response.headers)


class AccessLogTests(unittest.TestCase):
    def test_query_string_is_never_logged(self):
        install_access_log_redaction()
        logger = logging.getLogger("uvicorn.access")
        line = '127.0.0.1:5000 - "GET /auth/bling/callback HTTP/1.1" 200'
        path = "/auth/bling/callback?code=codigo-ficticio&state=state-ficticio"
        with self.assertLogs(logger, level="INFO") as log:
            logger.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:5000", "GET", path, "1.1", 200)
            logger.info(path)  # formato desconhecido é descartado
        self.assertEqual([record.getMessage() for record in log.records], [line])


class IsolationTests(unittest.IsolatedAsyncioTestCase):
    async def test_network_and_browser_are_blocked(self):
        async with httpx2.AsyncClient() as client:
            for url in ("https://mcp.bling.com.br/mcp", "https://api.openai.com/v1/responses"):
                with self.subTest(url=url), self.assertRaises(ExternalAccessBlocked):
                    await client.get(url)
        with self.assertRaises(ExternalAccessBlocked):
            await asyncio.open_connection("192.0.2.1", 443)
        with self.assertRaises(ExternalAccessBlocked):
            webbrowser.open("https://externo.example")

    async def test_the_demonstration_opens_only_the_name_it_was_given(self):
        with patch.object(isolation, "_let", {"localhost.example"}):
            isolation._check(b"localhost.example")
            for other in ("api.openai.com", "93.184.215.14"):
                with self.subTest(other), self.assertRaises(ExternalAccessBlocked):
                    isolation._check(other)
        self.assertEqual(isolation._let, set())


if __name__ == "__main__":
    unittest.main()
