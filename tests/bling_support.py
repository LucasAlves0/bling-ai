"""O Bling e a conexão simulados que os testes compartilham. Só dados fictícios, sem rede."""

import asyncio
import base64
import hashlib
import io
import json
import logging
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import httpx2
from app_support import BLING, CALLBACK_BASE, OWNER, app, client, sign_in
from connection_store import MemoryConnections
from isolation import block_external_access

from app.bling_mcp import BlingConnection, BlingConnections
from app.integrations.resilience import Pace
from app.log_safety import install_sdk_log_redaction

block_external_access()

ISSUER = "https://mcp.bling.com.br"
CODE = "codigo-ficticio"
ACCESS_TOKEN = "token-ficticio"
SHORT_SECRET = "s3gr3d0"
LONG_SECRET = "valor-ficticio-longo-0123456789abcdefghijklmnopqrstuvwxyz"


def tool(name: str, required: tuple[str, ...] = (), **parameters: dict) -> dict:
    schema = {"type": "object", "properties": parameters, "required": list(required)}
    return {"name": name, "inputSchema": schema, "annotations": {"readOnlyHint": True}}


def sales_tools() -> list[dict]:
    """Os parâmetros são os lidos no catálogo real em dezembro de 2026. Os tipos são uma suposição."""
    text, number = {"type": "string"}, {"type": "integer"}
    return [
        tool(
            "listSalesOrders",
            dataInicial=text,
            dataFinal=text,
            idsSituacoes={"type": "array", "items": number},
            pagina=number,
            limite={**number, "maximum": 100},
            fields={"type": "array", "items": text},
            buscar_tudo={"type": "boolean"},
        ),
        tool("getSalesOrder", ("idPedidoVenda",), idPedidoVenda=number),
        tool("listStatusModules"),
        tool("listStatusModuleTransitions", ("idModuloSistema",), idModuloSistema=number),
        {**tool("deleteSalesOrder", ("idPedidoVenda",), idPedidoVenda=number), "annotations": {"readOnlyHint": False}},
    ]


class FakeBling:
    """Simula descoberta, registro, token e endpoint MCP com as respostas publicadas pelo Bling."""

    def __init__(self, token_status: int = 200, token_body: dict | None = None) -> None:
        self.token_status = token_status
        self.token_body = token_body
        self.offered = "bling:read bling:write"  # o que o servidor anuncia
        self.granted: str | None = "bling:read"  # o que vem com o token
        self.registrations: list[dict] = []
        self.code_challenge: str | None = None
        self.token_requests: list[dict[str, str]] = []
        self.mcp_methods: list[str] = []
        self.tools = [tool("pedidos_listar"), tool("pedidos_obter"), tool("situacoes_listar")]

    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self.handle)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        path, method = request.url.path, request.method
        if path == "/.well-known/oauth-protected-resource" and method == "GET":
            return httpx2.Response(
                200,
                json={
                    "resource": f"{ISSUER}/mcp",
                    "authorization_servers": [ISSUER],
                    "scopes_supported": self.offered.split(),
                    "bearer_methods_supported": ["header"],
                },
            )
        if path == "/.well-known/oauth-authorization-server" and method == "GET":
            return httpx2.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "authorization_endpoint": f"{ISSUER}/authorize",
                    "token_endpoint": f"{ISSUER}/token",
                    "registration_endpoint": f"{ISSUER}/register",
                    "response_types_supported": ["code"],
                    "grant_types_supported": ["authorization_code", "refresh_token"],
                    "token_endpoint_auth_methods_supported": ["none"],
                    "code_challenge_methods_supported": ["S256"],
                    "scopes_supported": self.offered.split(),
                },
            )
        if path == "/register" and method == "POST":
            metadata = json.loads(request.content)
            self.registrations.append(metadata)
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
        return httpx2.Response(
            200,
            json={
                "access_token": ACCESS_TOKEN,
                "token_type": "Bearer",
                "expires_in": 3600,
                "refresh_token": "refresh-ficticio",
                **({"scope": self.granted} if self.granted else {}),
            },
        )

    def mcp(self, request: httpx2.Request) -> httpx2.Response:
        if request.headers.get("authorization") != f"Bearer {ACCESS_TOKEN}":
            return httpx2.Response(
                401,
                text="authentication required",
                headers={
                    "www-authenticate": (
                        f'Bearer scope="{self.offered}", '
                        f'resource_metadata="{ISSUER}/.well-known/oauth-protected-resource"'
                    ),
                },
            )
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
            return reply(
                {
                    "protocolVersion": message["params"]["protocolVersion"],
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "bling-simulado", "version": "0"},
                }
            )
        if method == "tools/list":
            if not (message.get("params") or {}).get("cursor"):
                return reply({"tools": self.tools[:-1], "nextCursor": "pagina-2"})
            return reply({"tools": self.tools[-1:]})
        return reply(error={"code": -32601, "message": "Method not found"})


class McpFlowTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.store = MemoryConnections()
        self.waits: list[float] = []
        self.connections = BlingConnections(BLING, self.store, pace=Pace(self.wait, self.clock, lambda: 1.0))
        changed = patch.object(app.state, "bling", self.connections)
        changed.start()
        self.addCleanup(changed.stop)

        self.sdk_log = io.StringIO()
        handler = install_sdk_log_redaction(self.sdk_log)
        self.addCleanup(install_sdk_log_redaction)  # volta a escrever no stderr
        handler.setLevel(logging.DEBUG)

        self.reading = sign_in(self)
        self.http = client()
        self.addAsyncCleanup(self.http.aclose)
        self.addAsyncCleanup(self.stop_attempts)

    async def wait(self, seconds: float) -> None:
        """Uma espera só avança o relógio: nenhum teste fica parado."""
        self.waits.append(seconds)
        await asyncio.sleep(0)

    def clock(self) -> float:
        return time.monotonic() + sum(self.waits)

    async def stop_attempts(self) -> None:
        await self.connections.close()

    def use(self, fake: FakeBling) -> FakeBling:
        self.connections.transport = fake.transport()
        self.connections._local.clear()
        self.store.companies.clear()
        return fake

    @property
    def connection(self) -> BlingConnection:
        return self.connections.of(OWNER)

    async def authorization_url(self, connection: BlingConnection | None = None) -> str:
        # Direto de onde a tentativa fica: a rota só mostra o endereço à sessão que começou.
        connection = connection or self.connection
        for _ in range(500):
            if url := self.store.companies[connection.who.company_id].view.url:
                return url
            if not connection.running:
                self.fail("O fluxo terminou antes de pedir a autorização.")
            await asyncio.sleep(0.01)
        self.fail("O SDK não chamou o redirect_handler.")

    def assert_no_login(self) -> None:
        """Nenhuma consulta pode começar uma autorização: só uma pessoa, em POST /auth/bling/connect."""
        self.assertFalse(self.connection.running)
        self.assertFalse(any(company.view.running for company in self.store.companies.values()))

    async def finished_status(self) -> dict:
        # Espera a tentativa, e não a resposta: cada consulta em andamento pergunta de novo por quem a começou.
        await asyncio.wait([self.connection._local.task], timeout=5)
        body = (await self.http.get("/auth/bling/status")).json()
        self.assertNotEqual(body["status"], "running")
        return body

    async def start_and_authorize(self, fake: FakeBling, **callback_extra: str) -> dict:
        self.assertEqual((await self.http.post("/auth/bling/connect")).status_code, 202)
        url = await self.authorization_url()
        query = parse_qs(urlparse(url).query)
        fake.code_challenge = query["code_challenge"][0]
        params = {"code": CODE, "state": query["state"][0], **callback_extra}
        callback = await self.http.get(f"{CALLBACK_BASE}/auth/bling/callback", params=params)
        self.callback_status = callback.status_code
        return query


CUSTOMER = "Cliente Fictício da Silva"
PROVIDER_TEXT = "detalhe-interno-ficticio"
RENEWED_TOKEN = "token-renovado-ficticio"
REVOKED = "nenhum"  # o Bling não aceita mais nem o acesso nem a renovação
PERIOD = {"data_inicial": "2026-12-01", "data_final": "2026-12-07"}


def order(number: int) -> dict:
    return {
        "id": 1000 + number,
        "numero": number,
        "data": "2026-12-02",
        "total": 10.5,
        "situacao": {"id": 9, "valor": 1},
        "contato": {"id": 1, "nome": CUSTOMER},
    }


# O Bling real acrescenta uma nota em texto depois do JSON.
BLING_NOTE = "\n---\nNota: resultado com campos selecionados (id, numero). Omita o parametro fields."


DETAIL_PATH = "/pedidos/vendas/1001"
STATUSES_PATH = "/pedidos/vendas/situacoes"


def module(module_id: int, name: str, description: str) -> dict:
    return {"id": module_id, "nome": name, "descricao": description, "criarSituacoes": True}


def transition(origin: tuple[int, str], target: tuple[int, str]) -> dict:
    def status(value: tuple[int, str]) -> dict:
        return {"id": value[0], "nome": value[1]}

    return {"id": 1, "ativo": True, "situacaoOrigem": status(origin), "situacaoDestino": status(target)}


def detailed_order(number: int) -> dict:
    """Todos os dados pessoais previstos no contrato, para conferir que são descartados."""
    return {
        **order(number),
        "numeroLoja": "",
        "dataSaida": "2026-12-03",
        "dataPrevista": "0000-00-00",
        "totalProdutos": 12.5,
        "outrasDespesas": 0,
        "desconto": {"valor": 2, "unidade": "REAL"},
        "contato": {"id": 1, "nome": CUSTOMER, "numeroDocumento": "00000000000"},
        "loja": {"id": 5, "unidadeNegocio": {"id": 6}},
        "observacoes": CUSTOMER,
        "observacoesInternas": CUSTOMER,
        "vendedor": {"id": 3},
        "itens": [
            {
                "id": 77,
                "codigo": "COD-1",
                "descricao": "Produto Fictício",
                "descricaoDetalhada": CUSTOMER,
                "unidade": "UN",
                "quantidade": 2,
                "valor": 6.25,
                "desconto": 0,
                "produto": {"id": 8},
            }
        ],
        "parcelas": [{"id": 1, "observacoes": CUSTOMER}],
        "transporte": {"frete": 0, "contato": {"nome": CUSTOMER}, "etiqueta": {"nome": CUSTOMER, "endereco": CUSTOMER}},
    }


def text_result(payload: object, note: str = BLING_NOTE, **extra: object) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(payload) + note}], **extra}


class SalesBling(FakeBling):
    """Acrescenta as ferramentas de vendas, revogação e renovação de acesso."""

    def __init__(self) -> None:
        super().__init__()
        self.tools = sales_tools()
        self.calls: list[dict] = []
        self.result: dict = text_result({"data": []})
        self.results: dict[str, dict] = {}  # por ferramenta; sem entrada, usa `result`
        self.pages: list[dict] = []  # páginas de listSalesOrders, na ordem; vazia, usa `result`
        self.rpc_error: dict | None = None
        self.accepted_token = ACCESS_TOKEN
        self.by_start: dict[str, dict] = {}  # a resposta de cada período, pela data inicial
        self.revoke_before_call = False
        self.call_delay = 0.0

    def transport(self) -> httpx2.MockTransport:
        async def handle(request: httpx2.Request) -> httpx2.Response:
            if self.call_delay and b"tools/call" in request.content:
                await asyncio.sleep(self.call_delay)
            return self.handle(request)

        return httpx2.MockTransport(handle)

    def token(self, request: httpx2.Request) -> httpx2.Response:
        form = parse_qs(request.content.decode())
        if form.get("grant_type") != ["refresh_token"]:
            self.accepted_token = ACCESS_TOKEN
            return super().token(request)
        self.token_requests.append({"grant_type": "refresh_token"})
        if self.accepted_token == REVOKED:
            return httpx2.Response(400, json={"error": "invalid_grant"})
        self.accepted_token = RENEWED_TOKEN
        return httpx2.Response(200, json={"access_token": RENEWED_TOKEN, "token_type": "Bearer", "expires_in": 3600})

    def mcp(self, request: httpx2.Request) -> httpx2.Response:
        if self.revoke_before_call and b"tools/call" in request.content:
            self.accepted_token = REVOKED
        if request.headers.get("authorization") == f"Bearer {self.accepted_token}":
            request.headers["authorization"] = f"Bearer {ACCESS_TOKEN}"
        else:
            request.headers.pop("authorization", None)
            return super().mcp(request)
        message = json.loads(request.content) if request.method == "POST" else {}
        if message.get("method") != "tools/call":
            return super().mcp(request)
        self.mcp_methods.append("tools/call")
        self.calls.append(message["params"])
        name = message["params"]["name"]
        result = self.results.get(name, self.result)
        if name == "listSalesOrders" and self.pages:
            result = self.pages[message["params"]["arguments"]["pagina"] - 1]
        if name == "listSalesOrders":
            result = self.by_start.get(message["params"]["arguments"]["dataInicial"], result)
        body = {"error": self.rpc_error} if self.rpc_error else {"result": result}
        return httpx2.Response(200, json={"jsonrpc": "2.0", "id": message["id"], **body})


class SalesOrdersTestCase(McpFlowTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.fake = self.use(SalesBling())

    async def connect(self) -> None:
        await self.start_and_authorize(self.fake)
        self.assertEqual((await self.finished_status())["status"], "succeeded")

    async def query(self, **params: object):
        return await self.http.get("/pedidos/vendas", params={**PERIOD, **params})
