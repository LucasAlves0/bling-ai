"""As entregas 6 a 14 em uma história só, com duas lojas que têm os mesmos códigos no Bling.

De verdade: conexão, fila, worker, banco, sessões, rotas, transmissão, análise de arquivos e painel. Simulados: o Bling,
os modelos, o analisador de ameaças e o leitor de imagens.
"""

import asyncio
import unittest
import uuid
from decimal import Decimal

from access_support import BRUNO
from app_support import app
from assistant_support import Reading
from session_support import FABIO, A, B, approve
from store_support import CANCELLED, DONE, OWNERS, X, Y, order
from test_attachment_data import MANUAL, DataTestCase
from test_links import DEPOSITO, NORTE, SUL
from test_session_routes import Browser

from app.assistant.contracts import Fault, ProviderFailed
from app.assistant.engine import ChatAssistant
from app.assistant.simulated import SimulatedProvider
from app.insights.alerts import evaluate
from app.offers.settings import Mode

STOCK = "Tem estoque do código 0012-A?"


class Gated(SimulatedProvider):
    """Começa a responder e espera, para algo mudar no meio."""

    def __init__(self) -> None:
        super().__init__()
        self.begun, self.go = asyncio.Event(), asyncio.Event()

    async def stream(self, model, prompt, *, seconds):
        self.begun.set()
        await self.go.wait()
        async for event in super().stream(model, prompt, seconds=seconds):
            yield event


class Down(SimulatedProvider):
    async def stream(self, model, prompt, *, seconds):
        raise ProviderFailed(Fault.OVERLOADED, charged=False)
        yield


class WholeTests(DataTestCase):
    async def ready(self) -> dict:
        """As duas lojas iguais em tudo, menos nas pessoas."""
        found = {}
        for company, unit, seller in ((A, DEPOSITO, FABIO), (B, SUL, self.hire(1, SUL, B))):
            owner = OWNERS[company]
            await self.store("101", unit, owner, company)
            await self.rule(company)
            await self.turn(Mode.LIVE, company)
            tab = await self.page(owner, company)
            wanted = {"tipo": "cancelamento", "titulo": "Cancelada", "para": ["proprietario", "gerente"]}
            version = (await tab.post("/painel/alertas/regras", **wanted)).json()["versao"]
            for path in ("simulacao", "ativacao"):
                answer = await tab.post(f"/painel/alertas/regras/{path}", versao=version)
                self.assertEqual(answer.status_code, 200, answer.text)
            await tab.post("/painel/alertas/ligacao", ligados=True)
            seat = await self.seat(seller, unit, 7, 101, company)
            found[company] = (tab, Browser(self.http, seat.session))
        self.stocked("10")
        return found

    async def sold(self, company, number: int, *products: str, status: int, name: str) -> None:
        self.fake.put(self.accounts[company], order(number, 7, 101, *products, status=status))
        self.assertEqual(await self.tell(number, name, company), 204)

    async def test_two_stores_with_the_same_codes_from_the_sale_to_the_panel(self):
        stores = await self.ready()
        # A mesma venda 501 nas duas. Em A, a peça sugerida entra e ela termina; em B, ela é cancelada.
        for company in (A, B):
            await self.sold(company, 501, X, status=6, name="ev-1")
        await self.work(self.projection, self.new_worker())
        for owner, seller in stores.values():
            offers = (await seller.get("/sugestoes")).json()["sugestoes"]
            self.assertEqual([one["venda"] for one in offers], ["9501"])
            await seller.post("/sugestoes/vistas", ids=[one["id"] for one in offers])
            self.assertEqual((await owner.get("/painel/alertas")).json()["alertas"], [])
        await self.sold(A, 501, X, Y, status=DONE, name="ev-2")
        await self.sold(B, 501, X, status=CANCELLED, name="ev-2")
        await self.work(self.projection, self.new_worker())
        await evaluate(self.worker)

        # Cada proprietário pergunta e manda um arquivo, ao mesmo tempo que o outro.
        async def ask(company) -> dict:
            tab = stores[company][0]
            place = await self.started(tab)
            one = await self.analysed(MANUAL, tab=tab, place=place)
            answer = await tab.post(
                f"/anexos/{one['id']}/dados", marca=None, codigo="0012-A", modelo=None, revisao=None, tensao=None
            )
            self.assertEqual(answer.status_code, 200, answer.text)
            end = await self.asks("Tem esta peça?", {"id": one["id"]}, tab=tab, place=place)
            self.assertEqual(end["situacao"]["estado"], "concluida")
            return {"conversa": place, "anexo": one["id"]}

        made = dict(zip((A, B), await asyncio.gather(ask(A), ask(B)), strict=True))

        for company, other, sums, alerts in (
            (A, B, ("1", "0"), []),
            (B, A, ("0", "1"), ["9501"]),
        ):
            with self.subTest(company=company):
                tab, seller = stores[company]
                view = (await tab.get("/painel/visao?dias=7")).json()
                found = {one["id"]: one["valor"] for one in view["indicadores"]}
                self.assertEqual(
                    tuple(Decimal(found[name]) for name in ("finalizadas", "canceladas")), tuple(map(Decimal, sums))
                )
                shown = (await tab.get("/painel/alertas")).json()["alertas"]
                self.assertEqual([one["numero"] for one in shown], alerts)
                usage = (await tab.get("/painel/uso")).json()
                self.assertEqual((usage["total"]["chamadas"], usage["total"]["sem_contagem"]), (1, 0))
                self.assertTrue(usage["so_simuladas"])
                parts = {one["id"]: one for one in (await tab.get("/painel/controles")).json()["controles"]}
                self.assertEqual({one["ligado"] for one in parts.values()}, {True})
                for path in (
                    f"/conversas/{made[other]['conversa']}",
                    f"/anexos/{made[other]['anexo']}/conteudo",
                ):
                    self.assertEqual((await tab.get(path)).status_code, 404)
                    self.assertEqual((await seller.get(path)).status_code, 404)
        self.assertEqual({(name, account) for _, account, name in self.fake.log if name == "getSalesOrder"},
                         {("getSalesOrder", 7), ("getSalesOrder", 9)})  # fmt: skip

    async def test_changing_company_in_the_middle_of_an_answer(self):
        """Fábio é vendedor em uma loja e gerente na outra, com a mesma conta."""
        provider = Gated()
        app.state.assistant = ChatAssistant([provider], self.products)
        tab = await self.page(FABIO, A)
        place = await self.started(tab)
        body = {"chave": str(uuid.uuid4()), "mensagem": STOCK, "anexos": []}
        reading = Reading(tab.code, f"/conversas/{place}/perguntas", body)
        await asyncio.wait_for(provider.begun.wait(), 30)
        moved = await tab.post("/sessao/empresa", empresa=str(B))
        self.assertEqual(moved.status_code, 200, moved.text)
        provider.go.set()
        events = await reading.rest()
        self.assertEqual([kind for kind, _ in events if kind == "dados"], [])
        # Com o código novo, a pessoa está na outra loja: a conversa da primeira não existe lá.
        self.assertEqual((await tab.get(f"/conversas/{place}")).status_code, 404)
        self.assertEqual((await tab.get("/conversas")).json()["recentes"], [])

    async def test_one_provider_down_and_the_budget_at_the_edge(self):
        app.state.assistant = ChatAssistant([Down(), SimulatedProvider("simulado-b")], self.products)
        approve(self, A, "simulado", "simulado-reserva", fallback=True)
        (events,) = await self.talk(self.tab, "Oi")
        self.assertEqual(events[-1][1]["situacao"]["estado"], "concluida")
        # Só cabe uma parte das perguntas feitas juntas. As outras são recusadas, e nenhuma passa do limite.
        self.query("DELETE FROM ai_usage")
        app.state.assistant = ChatAssistant([SimulatedProvider()], self.products)
        approve(self, A)
        await self.talk(self.tab, "Oi")
        reserved = self.value("SELECT max(reserved) FROM ai_usage")
        self.query("DELETE FROM ai_usage")
        approve(self, A, question_limit=reserved * 2, person_day_limit=reserved * 3, company_day_limit=reserved * 3)
        people = [self.tab, await self.page(BRUNO), *[await self.page(self.hire(n, NORTE)) for n in range(5, 13)]]
        ends = [
            found[-1][-1][1]["situacao"] for found in await asyncio.gather(*(self.talk(tab, "Oi") for tab in people))
        ]
        states = [one["estado"] for one in ends]
        self.assertIn("concluida", states)
        self.assertIn("orcamento", {one["falha"] for one in ends})
        self.assertLessEqual(self.value("SELECT sum(counted) FROM ai_usage"), reserved * 3)
        self.assertEqual((await self.tab.get("/painel/uso")).json()["total"]["chamadas"], states.count("concluida"))


if __name__ == "__main__":
    unittest.main()
