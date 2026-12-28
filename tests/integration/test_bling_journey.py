"""A entrega 6 de ponta a ponta: duas empresas fictícias, do login à revogação e à queda do Bling.

As rotas, a sessão, o banco e o SDK são os reais. Só o Bling é simulado, com uma conta por empresa.
"""

import unittest
from urllib.parse import parse_qs

import httpx2
import test_session_routes  # pelo módulo: importar a classe repetiria os testes dela
from access_support import BRUNO, DAVI, HUGO
from bling_support import order, text_result
from session_support import ANA, FABIO, A, B
from test_bling_storage import RotatingBling
from test_session_routes import ORDERS, Browser, SessionRouteTestCase

from app.bling_mcp import READ_TOOLS

PAGE, CHECK = "/integracoes", "/integracoes/bling/verificacao"
TOTAL = ORDERS.replace("/pedidos/vendas", "/pedidos/vendas/total")


class TwoAccounts(RotatingBling):
    """Cada autorização vale para uma conta, com os próprios pedidos. O número do pedido é o da conta."""

    def __init__(self) -> None:
        super().__init__()
        self.next_account = 0
        self.refused: set[str] = set()  # acessos retirados no Bling
        self.down: set[str] = set()  # contas que o Bling não consegue atender
        self.results = {
            "listStatusModules": text_result({"data": [{"id": 1, "nome": "Vendas", "descricao": ""}]}),
            "listStatusModuleTransitions": text_result(
                {"data": [{"situacaoOrigem": {"id": 9, "nome": "Atendido"}, "situacaoDestino": None}]}
            ),
        }

    def token(self, request: httpx2.Request) -> httpx2.Response:
        form = parse_qs(request.content.decode())
        if form["grant_type"] == ["refresh_token"]:  # só é pedida depois de uma recusa: o acesso foi retirado
            return httpx2.Response(400, json={"error": "invalid_grant"})
        answer = super().token(request)
        name = f"conta-{self.next_account}"
        return httpx2.Response(200, json={**answer.json(), "access_token": name, "refresh_token": f"renovar-{name}"})

    def mcp(self, request: httpx2.Request) -> httpx2.Response:
        account = request.headers.get("authorization", "").removeprefix("Bearer ")
        if account in self.down and b"tools/call" in request.content:
            return httpx2.Response(503, text="detalhe do provedor")
        self.accepted_token = None if account in self.refused else account
        if "-" in account:
            self.result = text_result({"_meta": {"has_more": False}, "data": [order(int(account.split("-")[1]))]})
        return super().mcp(request)


class JourneyTests(SessionRouteTestCase):
    _owner = test_session_routes.ConnectionOwnerTests
    address, answer, task = _owner.address, _owner.answer, _owner.task

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.fake = TwoAccounts()
        self.connections.transport = self.fake.transport()
        self.seen: list[str] = []  # tudo o que chegou a algum navegador

    async def connect(self, browser: Browser, company, account: int) -> None:
        self.fake.next_account = account
        self.assertEqual((await browser.post("/auth/bling/connect")).status_code, 202)
        await self.answer(await self.address(browser))
        await self.task(company)

    async def get(self, browser: Browser, path: str, status: int = 200) -> dict:
        answer = await browser.get(path)
        self.assertEqual(answer.status_code, status, answer.text)
        self.seen.append(answer.text)
        return answer.json()

    async def numbers(self, browser: Browser) -> list[int]:
        return [found["numero"] for found in (await self.get(browser, ORDERS))["pedidos"]]

    async def bling(self, browser: Browser) -> dict:
        return (await self.get(browser, PAGE))["conectores"][0]

    async def test_two_companies_from_the_login_to_the_unavailability(self):
        ana, davi = await self.signed_in(ANA), await self.signed_in(DAVI)
        for browser in (ana, davi):
            self.assertEqual((await self.bling(browser))["acesso"], "none")
            await self.get(browser, ORDERS, 409)
        self.assertEqual(self.fake.mcp_methods, [])  # nem abrir a tela nem tentar consultar falou com o Bling

        # Conectar e usar: cada empresa vê só os pedidos da própria conta.
        await self.connect(ana, A, 7)
        await self.get(davi, ORDERS, 409)
        await self.connect(davi, B, 9)
        self.assertEqual((await self.numbers(ana), await self.numbers(davi)), ([7], [9]))
        total = await self.get(ana, TOTAL)
        self.assertEqual((total["completo"], total["quantidade"]), (True, 1))
        verified = await ana.post(CHECK)
        self.assertEqual(verified.status_code, 200, verified.text)
        view = await self.bling(ana)
        self.assertEqual((view["acesso"], view["ultima_falha"], view["contrato"]["paradas"]), ("valid", None, []))
        self.assertIsNotNone(view["ultima_resposta"])

        # Quem não administra não vê a tela, não verifica e não desconecta. Quem administra, sim.
        for person, company in ((BRUNO, A), (FABIO, A), (FABIO, B)):
            other = await self.signed_in(person, company)
            for method, path in (("GET", PAGE), ("POST", CHECK), ("POST", "/auth/bling/disconnect")):
                self.refused(await other.send(method, path), 403, "sem_permissao")
        self.assertEqual((await self.bling(await self.signed_in(HUGO)))["acesso"], "valid")

        # O acesso de A é retirado no Bling: A precisa conectar de novo, e B não percebe.
        self.fake.refused.add("conta-7")
        await self.get(ana, ORDERS, 409)
        view = await self.bling(ana)
        self.assertEqual((view["acesso"], view["leitura"]), ("reconnect", None))
        self.assertEqual(await self.numbers(davi), [9])

        # A conecta de novo e depois desliga por conta própria, com a senha recente.
        await self.connect(ana, A, 8)
        self.assertEqual(await self.numbers(ana), [8])
        self.age(ana.code, total=11)
        self.refused(await ana.post("/auth/bling/disconnect"), 403, "confirmar_senha")
        self.assertEqual(await self.numbers(ana), [8])
        ana = await self.signed_in(ANA)
        self.assertEqual((await ana.post("/auth/bling/disconnect")).json(), {"remote_revocation": "done"})
        await self.get(ana, ORDERS, 409)
        view = await self.bling(ana)
        self.assertEqual((view["acesso"], view["revogacao"], view["ultima_resposta"]), ("disconnected", "done", None))

        # O Bling cai para B: nada de número inventado, e a última resposta boa continua à vista.
        before = (await self.bling(davi))["ultima_resposta"]
        self.fake.down.add("conta-9")
        with self.assertLogs("uvicorn.error", "WARNING"):
            failed = await self.get(davi, ORDERS, 502)
            await self.get(davi, TOTAL, 502)
        self.assertNotIn("pedidos", failed)
        view = await self.bling(davi)
        self.assertEqual((view["acesso"], view["ultima_resposta"], view["tentativas"]), ("valid", before, 3))
        self.assertIn("não conseguiu responder", view["ultima_falha"]["frase"])
        self.fake.down.clear()
        self.assertEqual(await self.numbers(davi), [9])
        self.assertIsNone((await self.bling(davi))["ultima_falha"])

        self.assertEqual({call["name"] for call in self.fake.calls} - READ_TOOLS, set())
        for secret in ("conta-7", "conta-8", "conta-9", "renovar-", "cliente-ficticio", "detalhe do provedor"):
            self.assertNotIn(secret, "".join(self.seen))
        trail = "SELECT company_id, action FROM audit_events WHERE resource_type = 'connection' ORDER BY id"
        self.assertEqual(
            self.query(trail),
            [
                (A, "connection.established"),
                (B, "connection.established"),
                (A, "connection.established"),
                (A, "connection.revoked"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
