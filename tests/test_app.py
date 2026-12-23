"""Contrato público da API, proteções HTTP e isolamento da própria suíte."""

import asyncio
import json
import logging
import unittest
import webbrowser

import httpx
import httpx2
from isolation import ExternalAccessBlocked, block_external_access

from app import bling_mcp
from app.http_security import MAX_BODY_BYTES
from app.log_safety import install_access_log_redaction
from app.main import app

block_external_access()

# Toda a superfície HTTP da aplicação. Uma rota nova, sobretudo de escrita, precisa entrar aqui.
PUBLIC_API = {
    ("GET", "/health"),
    ("GET", "/ready"),
    ("POST", "/auth/bling/connect"),
    ("GET", "/auth/bling/status"),
    ("GET", "/auth/bling/tools"),
    ("GET", "/auth/bling/callback"),
    ("GET", "/pedidos/vendas"),
    ("GET", "/pedidos/vendas/situacoes"),
    ("GET", "/pedidos/vendas/total"),
    ("GET", "/pedidos/vendas/{id_pedido}"),
    ("POST", "/chat"),
    ("POST", "/convites/consulta"),
    ("POST", "/convites/aceite"),
}


class AppTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000")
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
            ("127.0.0.1:8000", 200),
            ("localhost:8000", 200),
            ("externo.example", 400),
            ("127.0.0.1.externo.example", 400),
        ):
            with self.subTest(host=host):
                self.assertEqual((await self.http.get("/health", headers={"host": host})).status_code, status_code)

    async def test_actions_from_other_sites_are_rejected_before_running(self):
        for origin in ("https://externo.example", "http://127.0.0.1:9999", "null", ""):
            for path in ("/auth/bling/connect", "/chat", "/convites/consulta", "/convites/aceite"):
                with self.subTest(origin=origin, path=path):
                    response = await self.http.post(path, headers={"origin": origin}, json={"mensagem": "oi"})
                    self.assertEqual(response.status_code, 403)
        self.assertNotEqual(bling_mcp.get_status().status, "running")

    async def test_own_page_and_clients_without_origin_are_accepted(self):
        for headers in ({}, {"origin": "http://127.0.0.1:8000"}):
            with self.subTest(headers=headers):
                # 422: passou pela proteção e parou na validação da mensagem vazia.
                self.assertEqual(
                    (await self.http.post("/chat", headers=headers, json={"mensagem": " "})).status_code, 422
                )

    async def test_refused_fields_are_not_repeated_in_the_answer(self):
        """A resposta padrão do FastAPI devolve o valor recusado, que pode ser uma senha."""
        secret = "senha-ficticia-secreta"
        wrong = {"tipo": "conta_existente", "codigo": [secret], "senha": {"x": secret}}
        for path, body in (("/convites/aceite", wrong), ("/chat", {"mensagem": [secret]}), ("/chat", secret)):
            with self.subTest(path=path, body=type(body).__name__):
                response = await self.http.post(path, json=body)
                self.assertEqual(response.status_code, 422)
                self.assertNotIn(secret, response.text)
                self.assertEqual(set(response.json()["detail"][0]), {"type", "loc", "msg"})

    async def test_large_requests_are_refused(self):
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

    async def test_invitations_need_the_database(self):
        for path, body in (
            ("/convites/consulta", {"codigo": "x"}),
            ("/convites/aceite", {"codigo": "x", "tipo": "conta_existente", "senha": "x"}),
        ):
            self.assertEqual((await self.http.post(path, json=body)).status_code, 503)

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


if __name__ == "__main__":
    unittest.main()
