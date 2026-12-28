"""D6-09: quem pediu e a conexão são conferidos imediatamente antes de cada consulta ao Bling, e não só no começo.

Uma consulta que já saiu não volta; o que se prova é que nenhuma outra sai depois da mudança. As mudanças acontecem
dentro das respostas do Bling simulado, então nenhum resultado depende da velocidade da máquina.
"""

import unittest
from unittest.mock import patch

import httpx2
from app_support import OWNER
from bling_support import SalesOrdersTestCase, order, text_result

from app.access.permissions import AccessDenied
from app.mcp_auth import ConnectionChanged

CATALOG, CALL = b'"tools/list"', b'"tools/call"'


class AuthorizationTests(SalesOrdersTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.fake.result = text_result({"data": [order(1)]})
        await self.connect()
        self.fake.calls.clear()
        self.fake.mcp_methods.clear()
        self.permitted, self.asked = True, 0

    async def allowed(self) -> bool:
        self.asked += 1
        return self.permitted

    def revoke(self) -> None:
        self.permitted = False

    def reconnect(self) -> None:
        """Outra conta entrou no lugar, como `save` faria."""
        mine = self.store.companies[OWNER.company_id]
        mine.link = mine.link.__class__(**{**mine.link.__dict__, "generation": mine.link.generation + 1})
        mine.authorization = mine.authorization.__class__(
            **{**mine.authorization.__dict__, "generation": mine.link.generation}
        )

    def during(self, content: bytes, change, *, status: int | None = None):
        """`change` acontece enquanto o Bling responde à primeira requisição deste tipo."""
        healthy, waiting = type(self.fake).mcp, [change]

        def mcp(request: httpx2.Request) -> httpx2.Response:
            if request.method != "POST" or content not in request.content or not waiting:
                return healthy(self.fake, request)
            waiting.pop()()
            return httpx2.Response(status) if status else healthy(self.fake, request)

        return patch.object(self.fake, "mcp", mcp)

    CHANGES = ((revoke, AccessDenied), (reconnect, ConnectionChanged))

    async def refused(self, change, error, operation, *, during: bytes, status: int | None = None) -> None:
        self.permitted = True
        self.fake.calls.clear()
        with self.during(during, lambda: change(self), status=status), self.assertRaises(error):
            await operation(self.connection.reading(self.allowed))

    async def test_what_changes_while_the_catalog_is_read_stops_the_query(self):
        for change, error in self.CHANGES:
            with self.subTest(change=change.__name__):
                await self.refused(
                    change, error, lambda bling: bling.call_read_tool("listStatusModules", {}), during=CATALOG
                )
                self.assertEqual(self.fake.calls, [])

    async def test_the_next_page_is_asked_again_even_with_an_immediate_turn(self):
        async def two_pages(bling) -> None:
            async with bling.kept_open():
                await bling.call_read_tool("listStatusModules", {})
                await bling.call_read_tool("listStatusModules", {})

        self.permitted = True
        with self.during(CALL, self.revoke), self.assertRaises(AccessDenied):
            await two_pages(self.connection.reading(self.allowed))
        self.assertEqual(len(self.fake.calls), 1)  # a que já tinha saído

    async def test_a_retry_is_a_new_query(self):
        for change, error in self.CHANGES:
            with self.subTest(change=change.__name__):
                await self.refused(
                    change, error, lambda bling: bling.call_read_tool("listStatusModules", {}), during=CALL, status=503
                )
                self.assertEqual(self.fake.calls, [])

    async def test_a_renewal_in_the_middle_is_also_a_wait(self):
        """O Bling recusou o acesso, e a consulta sairia de novo com o renovado."""
        renew = type(self.fake).token

        def token(request: httpx2.Request) -> httpx2.Response:
            self.revoke()
            return renew(self.fake, request)

        self.fake.accepted_token = "outro-token-ficticio"  # noqa: S105 (não é um segredo)
        with patch.object(self.fake, "token", token), self.assertRaises(AccessDenied):
            await self.connection.reading(self.allowed).call_read_tool("listStatusModules", {})
        self.assertEqual((len(self.fake.token_requests), self.fake.calls), (2, []))

    async def test_a_total_stops_at_the_page_where_the_person_left(self):
        self.fake.result = text_result({"data": [order(1)], "_meta": {"has_more": True}})

        async def pages(bling) -> None:
            for page in range(1, 5):
                await bling.call_read_tool("listSalesOrders", {"dataInicial": "2026-12-01", "pagina": page})
                if page == 2:
                    self.revoke()

        self.permitted = True
        with self.assertRaises(AccessDenied):
            await pages(self.connection.reading(self.allowed))
        self.assertEqual([call["arguments"]["pagina"] for call in self.fake.calls], [1, 2])


if __name__ == "__main__":
    unittest.main()
