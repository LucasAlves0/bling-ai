"""Fluxo real do SDK MCP 2.3.0 contra um servidor Bling simulado, sem rede.

Percorre: POST /auth/bling/connect -> 401 -> descoberta -> registro dinâmico ->
redirect_handler (navegador simulado) -> GET /auth/bling/callback -> troca de token
com PKCE -> sessão MCP -> list_tools() em duas páginas -> GET /auth/bling/status.
"""

import asyncio
import base64
import hashlib
import io
import json
import logging
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse

import httpx
import httpx2
from isolation import block_external_access

from app import bling_mcp, mcp_auth
from app.log_safety import install_sdk_log_redaction
from app.main import app
from app.mcp_auth import InMemoryTokenStorage

block_external_access()

ISSUER = "https://mcp.bling.com.br"
CODE = "codigo-ficticio"
ACCESS_TOKEN = "token-ficticio"
SHORT_SECRET = "s3gr3d0"
LONG_SECRET = "valor-ficticio-longo-0123456789abcdefghijklmnopqrstuvwxyz"


class FakeBling:
    """Simula descoberta, registro, token e endpoint MCP com as respostas publicadas pelo Bling."""

    def __init__(self, token_status: int = 200, token_body: dict | None = None) -> None:
        self.token_status = token_status
        self.token_body = token_body
        self.code_challenge: str | None = None
        self.token_requests: list[dict[str, str]] = []
        self.mcp_methods: list[str] = []

    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self.handle)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        path, method = request.url.path, request.method
        if path == "/.well-known/oauth-protected-resource" and method == "GET":
            return httpx2.Response(200, json={
                "resource": f"{ISSUER}/mcp",
                "authorization_servers": [ISSUER],
                "scopes_supported": ["bling:read", "bling:write"],
                "bearer_methods_supported": ["header"],
            })
        if path == "/.well-known/oauth-authorization-server" and method == "GET":
            return httpx2.Response(200, json={
                "issuer": ISSUER,
                "authorization_endpoint": f"{ISSUER}/authorize",
                "token_endpoint": f"{ISSUER}/token",
                "registration_endpoint": f"{ISSUER}/register",
                "response_types_supported": ["code"],
                "grant_types_supported": ["authorization_code", "refresh_token"],
                "token_endpoint_auth_methods_supported": ["none"],
                "code_challenge_methods_supported": ["S256"],
                "scopes_supported": ["bling:read", "bling:write"],
            })
        if path == "/register" and method == "POST":
            metadata = json.loads(request.content)
            return httpx2.Response(201, json={**metadata, "client_id": "cliente-ficticio"})
        if path == "/token" and method == "POST":
            return self.token(request)
        if path == "/mcp":
            return self.mcp(request)
        return httpx2.Response(404, text="not found")

    def token(self, request: httpx2.Request) -> httpx2.Response:
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.token_requests.append(form)
        if self.token_body is not None:
            return httpx2.Response(self.token_status, json=self.token_body)
        verifier_hash = hashlib.sha256(form.get("code_verifier", "").encode()).digest()
        challenge = base64.urlsafe_b64encode(verifier_hash).rstrip(b"=").decode()
        if form.get("code") != CODE or challenge != self.code_challenge:
            return httpx2.Response(400, json={"error": "invalid_grant"})
        return httpx2.Response(200, json={
            "access_token": ACCESS_TOKEN,
            "token_type": "Bearer",
            "expires_in": 3600,
            "refresh_token": "refresh-ficticio",
            "scope": "bling:read bling:write",
        })

    def mcp(self, request: httpx2.Request) -> httpx2.Response:
        if request.headers.get("authorization") != f"Bearer {ACCESS_TOKEN}":
            return httpx2.Response(401, text="authentication required", headers={
                "www-authenticate": (
                    'Bearer scope="bling:read bling:write", '
                    f'resource_metadata="{ISSUER}/.well-known/oauth-protected-resource"'
                ),
            })
        if request.method == "GET":
            return httpx2.Response(405)
        if request.method == "DELETE":
            return httpx2.Response(200)

        message = json.loads(request.content)
        method = message.get("method")
        self.mcp_methods.append(method)
        if "id" not in message:
            return httpx2.Response(202)

        def reply(result: dict | None = None, error: dict | None = None) -> httpx2.Response:
            body = {"jsonrpc": "2.0", "id": message["id"]}
            body.update({"error": error} if error else {"result": result})
            return httpx2.Response(200, json=body, headers={"mcp-session-id": "sessao-ficticia"})

        if method == "initialize":
            return reply({
                "protocolVersion": message["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "bling-simulado", "version": "0"},
            })
        if method == "tools/list":
            tool = lambda name: {"name": name, "inputSchema": {"type": "object"}}  # noqa: E731
            if not (message.get("params") or {}).get("cursor"):
                return reply({"tools": [tool("pedidos_listar"), tool("pedidos_obter")], "nextCursor": "pagina-2"})
            return reply({"tools": [tool("situacoes_listar")]})
        return reply(error={"code": -32601, "message": "Method not found"})


class McpFlowTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        mcp_auth._attempt = None
        bling_mcp._status = bling_mcp.ConnectionStatus()
        bling_mcp._task = None
        bling_mcp._catalog = []
        bling_mcp._storage = InMemoryTokenStorage()
        bling_mcp._provider = None
        self.addCleanup(setattr, bling_mcp, "_http_transport", None)

        self.browser = AsyncMock()
        patcher = patch("app.mcp_auth.open_browser", self.browser)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.sdk_log = io.StringIO()
        handler = install_sdk_log_redaction(self.sdk_log)
        self.addCleanup(install_sdk_log_redaction)  # volta a escrever no stderr
        handler.setLevel(logging.DEBUG)

        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000")
        self.addAsyncCleanup(self.http.aclose)

    def use(self, fake: FakeBling) -> FakeBling:
        bling_mcp._http_transport = fake.transport()
        return fake

    async def authorization_url(self) -> str:
        for _ in range(500):
            if self.browser.await_args is not None:
                return self.browser.await_args.args[0]
            if (await self.http.get("/auth/bling/status")).json()["status"] != "running":
                self.fail("O fluxo terminou antes de abrir o navegador.")
            await asyncio.sleep(0.01)
        self.fail("O SDK não chamou o redirect_handler.")

    async def finished_status(self) -> dict:
        for _ in range(500):
            body = (await self.http.get("/auth/bling/status")).json()
            if body["status"] != "running":
                return body
            await asyncio.sleep(0.01)
        self.fail("A conexão não terminou.")

    async def start_and_authorize(self, fake: FakeBling, **callback_extra: str) -> dict:
        self.assertEqual((await self.http.post("/auth/bling/connect")).status_code, 202)
        url = await self.authorization_url()
        query = parse_qs(urlparse(url).query)
        fake.code_challenge = query["code_challenge"][0]
        params = {"code": CODE, "state": query["state"][0], **callback_extra}
        callback = await self.http.get("/auth/bling/callback", params=params)
        self.callback_status = callback.status_code
        return query


class EndToEndTests(McpFlowTestCase):
    async def test_connect_authorizes_and_lists_tools_in_two_pages(self):
        fake = self.use(FakeBling())
        with self.assertLogs("uvicorn.error", level="INFO") as app_log:
            query = await self.start_and_authorize(fake, iss=ISSUER)
            body = await self.finished_status()

        self.assertEqual(self.callback_status, 200)
        self.assertEqual(body, {
            "status": "succeeded",
            "tools": ["pedidos_listar", "pedidos_obter", "situacoes_listar"],
            "error": None,
        })
        # Autorização com PKCE e escopo escolhido pelo SDK a partir da descoberta.
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertEqual(query["redirect_uri"], ["http://127.0.0.1:8000/auth/bling/callback"])
        self.assertEqual(query["scope"], ["bling:read bling:write"])
        self.assertEqual(fake.token_requests[0]["grant_type"], "authorization_code")
        # Sessão inicializada, listagem em duas páginas e nenhuma ferramenta executada.
        self.assertIn("initialize", fake.mcp_methods)
        self.assertEqual(fake.mcp_methods.count("tools/list"), 2)
        self.assertNotIn("tools/call", fake.mcp_methods)
        # Tokens ficam só no armazenamento em memória.
        self.assertEqual(bling_mcp._storage.tokens.access_token, ACCESS_TOKEN)
        for text in ("\n".join(app_log.output), self.sdk_log.getvalue(), json.dumps(body)):
            for value in (ACCESS_TOKEN, CODE, query["state"][0]):
                self.assertNotIn(value, text)

    async def test_tool_contracts_are_available_after_connecting(self):
        self.assertEqual((await self.http.get("/auth/bling/tools")).status_code, 409)

        fake = self.use(FakeBling())
        await self.start_and_authorize(fake)
        await self.finished_status()
        requests_before = len(fake.mcp_methods)

        tools = (await self.http.get("/auth/bling/tools")).json()
        self.assertEqual([t["name"] for t in tools], ["pedidos_listar", "pedidos_obter", "situacoes_listar"])
        self.assertEqual(tools[0]["input_schema"], {"type": "object"})
        found = (await self.http.get("/auth/bling/tools", params={"search": "SITUACOES"})).json()
        self.assertEqual([t["name"] for t in found], ["situacoes_listar"])
        self.assertEqual(len(fake.mcp_methods), requests_before)  # nada foi pedido ao servidor

    async def test_second_connect_reuses_tokens_without_browser(self):
        fake = self.use(FakeBling())
        await self.start_and_authorize(fake)
        self.assertEqual((await self.finished_status())["status"], "succeeded")
        self.browser.reset_mock()

        self.assertEqual((await self.http.post("/auth/bling/connect")).status_code, 202)
        body = await self.finished_status()
        self.assertEqual(body["status"], "succeeded")
        self.browser.assert_not_awaited()


class FailureReportingTests(McpFlowTestCase):
    """Falhas com valores fictícios curtos e longos: status e logs sem os valores."""

    def assert_hidden(self, *texts: str, extra: tuple[str, ...] = ()) -> None:
        for text in texts:
            for value in (SHORT_SECRET, LONG_SECRET, CODE, ACCESS_TOKEN, *extra):
                self.assertNotIn(value, text)
            self.assertNotIn("?", text.replace("detalhes omitidos", ""))

    async def run_failing(self, fake: FakeBling, **callback_extra: str) -> tuple[dict, str, dict]:
        self.use(fake)
        with self.assertLogs("uvicorn.error", level="INFO") as app_log:
            query = await self.start_and_authorize(fake, **callback_extra)
            body = await self.finished_status()
        app_text = "\n".join(app_log.output)
        self.assert_hidden(json.dumps(body), app_text, self.sdk_log.getvalue(), extra=(query["state"][0],))
        return body, app_text, query

    async def test_token_exchange_failure_keeps_status_code_only(self):
        fake = FakeBling(token_status=400, token_body={
            "error": "invalid_grant", "error_description": f"{SHORT_SECRET} {LONG_SECRET}",
        })
        body, app_text, _ = await self.run_failing(fake)
        self.assertEqual(body["status"], "failed")
        self.assertEqual(body["error"], {
            "stage": "token_exchange", "message": "Falha na troca do código por token (HTTP 400).",
        })
        self.assertIn("token_exchange", app_text)
        # O SDK registrou a exceção; o handler seguro manteve só o tipo.
        self.assertIn("(exceção: OAuthTokenError)", self.sdk_log.getvalue())

    async def test_issuer_mismatch_is_reported_by_stage(self):
        body, _, _ = await self.run_failing(FakeBling(), iss=f"https://{SHORT_SECRET}.example.test")
        self.assertEqual(body["error"]["stage"], "issuer")
        self.assertIn("(exceção: OAuthFlowError)", self.sdk_log.getvalue())

    async def test_refusal_is_reported_with_known_code(self):
        fake = self.use(FakeBling())
        self.assertEqual((await self.http.post("/auth/bling/connect")).status_code, 202)
        state = parse_qs(urlparse(await self.authorization_url()).query)["state"][0]
        response = await self.http.get("/auth/bling/callback", params={
            "error": "access_denied", "error_description": LONG_SECRET, "state": state,
        })
        self.assertEqual(response.status_code, 400)
        body = await self.finished_status()
        self.assertEqual(body["error"], {
            "stage": "authorization", "message": "Autorização recusada pelo provedor (access_denied).",
        })
        self.assert_hidden(response.text, json.dumps(body), self.sdk_log.getvalue(), extra=(state,))
        self.assertEqual(fake.token_requests, [])

    async def test_timeout_is_reported(self):
        self.use(FakeBling())
        with patch("app.mcp_auth.AUTH_TIMEOUT_SECONDS", 0.05), \
             patch.object(mcp_auth.wait_for_authorization, "__defaults__", (0.05,)):
            self.assertEqual((await self.http.post("/auth/bling/connect")).status_code, 202)
            body = await self.finished_status()
        self.assertEqual(body["error"], {
            "stage": "authorization", "message": "Tempo esgotado aguardando a autorização no navegador.",
        })


class DescribeFailureTests(unittest.TestCase):
    def test_messages_are_fixed_for_short_and_long_values(self):
        from mcp.client.auth import OAuthFlowError, OAuthRegistrationError, OAuthTokenError
        from mcp.shared.exceptions import MCPError

        cases = [
            (OAuthTokenError(f"Token exchange failed (401): {SHORT_SECRET}"), "token_exchange"),
            (OAuthTokenError(f"Invalid token response: {LONG_SECRET}"), "token_exchange"),
            (OAuthRegistrationError(f"Registration failed: 400 {SHORT_SECRET}"), "client_registration"),
            (OAuthFlowError(f"State parameter mismatch: {SHORT_SECRET} != {LONG_SECRET}"), "authorization"),
            (OAuthFlowError(f"Authorization response iss mismatch: {SHORT_SECRET} != x"), "issuer"),
            (OAuthFlowError(f"Authorization server metadata issuer mismatch: {LONG_SECRET} != x"), "issuer"),
            (OAuthFlowError(f"qualquer coisa ?code={SHORT_SECRET}"), "authorization"),
            (MCPError(-32603, f"falha {SHORT_SECRET}"), "mcp_session"),
            (httpx2.ConnectError(f"https://x.test/?a={SHORT_SECRET}"), "network"),
            (ValueError(SHORT_SECRET), "unexpected"),
            (ExceptionGroup("g", [RuntimeError(LONG_SECRET), OAuthTokenError(SHORT_SECRET)]), "token_exchange"),
        ]
        for exc, stage in cases:
            with self.subTest(exc=type(exc).__name__, stage=stage):
                failure = bling_mcp.describe_failure(exc)
                self.assertEqual(failure.stage, stage)
                self.assertNotIn(SHORT_SECRET, failure.message)
                self.assertNotIn(LONG_SECRET, failure.message)


class SdkLogRedactionTests(unittest.TestCase):
    def test_sdk_records_keep_only_level_logger_and_exception_type(self):
        stream = io.StringIO()
        install_sdk_log_redaction(stream)
        self.addCleanup(install_sdk_log_redaction)
        oauth_logger = logging.getLogger("mcp.client.auth.oauth2")
        try:
            raise ValueError(f"corpo {SHORT_SECRET} {LONG_SECRET}")
        except ValueError:
            oauth_logger.exception("OAuth flow error %s", SHORT_SECRET)
        logging.getLogger("mcp.client.streamable_http").warning(f"Session termination failed: {SHORT_SECRET}")
        logging.getLogger("client").warning("sessão %s", SHORT_SECRET)
        logging.getLogger("httpx2").warning("GET https://x.test/?code=%s", SHORT_SECRET)

        text = stream.getvalue()
        self.assertEqual(len(text.strip().splitlines()), 4)
        self.assertIn("[mcp.client.auth.oauth2]", text)
        self.assertIn("(exceção: ValueError)", text)
        for value in (SHORT_SECRET, LONG_SECRET, "?code"):
            self.assertNotIn(value, text)


if __name__ == "__main__":
    unittest.main()
