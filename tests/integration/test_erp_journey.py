"""Os outros módulos do Bling pelo chat, com banco, sessão, conexão e ritmo de verdade. Só o Bling é simulado.

Esta é a única instalação com eles ligados: a do repositório lê apenas vendas.
"""

import json
import unittest
from unittest.mock import patch

import httpx2
from access_support import BRUNO, DAVI
from app_support import app
from bling_support import text_result, tool
from session_support import ANA, FABIO, A, B
from test_answers_about_the_store import AnswerTestCase

from app.assistant.engine import ChatAssistant
from app.assistant.simulated import SimulatedProvider
from app.erp.coverage import TOOLS, Data, operations, sample, tools_of

QUESTION = "Contas a receber em aberto entre 1 e 7 de dezembro de 2026"
PERSON = "Cliente Fictício da Silva"


def bill(number: int, value: float) -> dict:
    return {
        "id": number, "situacao": 1, "vencimento": "2026-12-05", "valor": value,
        "contato": {"id": 5, "nome": PERSON, "numeroDocumento": "111.222.333-44"},
    }  # fmt: skip


class ErpJourneyTests(AnswerTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        names = tools_of({Data.FINANCE, Data.FISCAL})
        for name in sorted(names):
            required = tuple(key for key, kind in operations()[TOOLS[name]].parameters.items() if kind.endswith("!"))
            self.fake.tools.append(tool(name, required, **{key: {} for key in operations()[TOOLS[name]].parameters}))
        self.replace(self.connections, "more", {name: sample(name) for name in names})
        self.replace(app.state, "assistant", ChatAssistant([SimulatedProvider()], self.products, erp=True))
        answer = self.fake.mcp

        def mcp(request: httpx2.Request) -> httpx2.Response:
            """Cada conta tem as próprias contas a receber."""
            if b"listAccountReceivables" in request.content:
                account = int(request.headers["authorization"].rpartition("-")[2])
                self.asked.append(json.loads(request.content)["params"]["arguments"])
                rows = {"data": [bill(1, account * 100.5)], "_meta": {"has_more": False}}
                self.fake.results["listAccountReceivables"] = text_result(rows)
            return answer(request)

        self.asked: list[dict] = []
        self.replace(self.fake, "mcp", mcp)

    def replace(self, target, name, value) -> None:
        changed = patch.object(target, name, value)
        changed.start()
        self.addCleanup(changed.stop)

    async def test_each_company_reads_its_own_bills_and_keeps_none(self) -> None:
        for person, company, total in ((ANA, A, "R$ 703,50"), (DAVI, B, "R$ 904,50")):
            answer, (table,) = await self.replied(await self.page(person, company), QUESTION)
            self.assertEqual((answer["estado"], answer["tipo"]), ("concluida", "consulta"), answer)
            self.assertIn(f"somando {total}", answer["texto"])
            self.assertEqual(table["linhas"], [["05/12/2026", PERSON, "Em aberto", total]])
        self.assertEqual(self.asked[0]["dataInicial"], "2026-12-01")
        kept = str(self.query("SELECT * FROM chat_answers"))
        for private in (PERSON, "111.222"):
            self.assertNotIn(private, kept)
        self.assertEqual(self.value("SELECT needs FROM chat_answers LIMIT 1"), "view_finance+view_customers")

    async def test_who_may_not_see_it_never_reaches_the_bling(self) -> None:
        for person in (BRUNO, FABIO):
            with self.subTest(person):
                answer, shown = await self.replied(await self.page(person), QUESTION)
                self.assertNotEqual(answer["tipo"], "consulta")
                self.assertEqual(shown, [])
        self.assertEqual(self.asked, [])

    async def test_an_answer_is_hidden_from_who_lost_the_permission(self) -> None:
        tab = await self.page(ANA)
        await self.replied(tab, QUESTION)
        self.assertIn("703,50", str((await self.read_back(tab)).json()))
        for person, role in ((BRUNO, "owner"), (ANA, "admin")):  # a empresa nunca fica sem proprietário
            self.query(
                "UPDATE company_memberships SET role = %s WHERE user_id = %s AND company_id = %s", role, person, A
            )
        self.assertNotIn("703,50", (await self.read_back(await self.page(ANA))).text)

    async def read_back(self, tab):
        conversation = self.value("SELECT id FROM conversations WHERE user_id = %s", ANA)
        return await tab.get(f"/conversas/{conversation}")

    async def test_a_tool_the_bling_does_not_offer_is_a_failure(self) -> None:
        self.fake.tools = [one for one in self.fake.tools if one["name"] != "listAccountReceivables"]
        with self.assertLogs("uvicorn.error", "ERROR"):
            (events,) = await self.talk(await self.page(ANA), QUESTION)
        self.assertEqual(events[-1][1]["situacao"]["falha"], "consulta")
        self.assertEqual(self.asked, [])


if __name__ == "__main__":
    unittest.main()
