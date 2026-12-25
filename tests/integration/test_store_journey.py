"""As entregas 6 a 9 em uma história só, do aviso do Bling à venda finalizada, com duas empresas que não se misturam.

De verdade: conexão, ritmo, entrada dos avisos, fila, worker, banco, sessões, rotas e página. Simulados: o Bling e o
serviço de avisos do navegador. Os códigos de loja, vendedor, pedido e produto são **os mesmos** nas duas empresas.
"""

import json
import unittest
from unittest.mock import patch

import httpx
from access_support import BRUNO, DAVI, HUGO, identity
from app_support import BASE, app
from offer_support import CONTENT
from push_support import PUSH, FakeChrome, FakeTransport
from session_support import ANA, FABIO, SETTINGS, A, B
from store_support import DONE, OTHER, SETTINGS_BLING, StoreTestCase, X, Y, order
from test_links import DEPOSITO, NORTE, SUL
from test_session_routes import Browser

from app.access.links import PlaceKind
from app.application import create_app
from app.bling_mcp import READ_TOOLS
from app.config import PosSettings, WorkerDatabase
from app.offers import rules
from app.offers.push import OfferPusher
from app.offers.settings import Mode

INBOX = "/sugestoes"
OPERATIONS = "/operacoes"


class StoreJourneyTests(StoreTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        changed = patch.object(app.state, "pos", PosSettings(_env_file=None, **PUSH))
        changed.start()
        self.addCleanup(changed.stop)
        self.chrome = FakeTransport()

    async def deliver(self) -> int:
        keys = SETTINGS_BLING.keys()
        return await OfferPusher(self.open(WorkerDatabase), SETTINGS, keys, self.chrome, live=True).deliver()

    async def ready(self) -> None:
        """Lojas, depósitos, vendedores, computadores, regras e estoque. Tudo igual nas duas, menos as pessoas."""
        for store, deposit, unit in (("101", "10", DEPOSITO), ("102", "20", NORTE)):
            await self.store(store, unit)
            await self.store(deposit, unit, kind=PlaceKind.DEPOSIT)
            self.stocked(deposit)
        await self.store("101", SUL, DAVI, B)
        await self.store("10", SUL, DAVI, B, kind=PlaceKind.DEPOSIT)
        for company in (A, B):
            await self.rule(company)
            await self.turn(Mode.LIVE, company)
        # Bruno é gerente só da Norte.
        self.query("DELETE FROM unit_memberships WHERE user_id = %s AND unit_id <> %s", BRUNO, NORTE)
        self.fabio = await self.seat(FABIO, DEPOSITO, 7, 101)
        self.nina = await self.seat(self.hire(1, NORTE), NORTE, 8, 102)
        self.elisa = await self.seat(self.hire(2, SUL, B), SUL, 7, 101, B)

    def at(self, seller) -> Browser:
        return Browser(self.http, seller.session)

    async def seen(self, tab: Browser) -> list[str]:
        """Os números das vendas com sugestão na tela desta pessoa."""
        answer = await tab.get(INBOX)
        self.assertEqual(answer.status_code, 200, answer.text)
        return [one["venda"] for one in answer.json()["sugestoes"]]

    async def test_from_the_sale_to_the_result(self):
        await self.ready()
        tabs = [self.at(seller) for seller in (self.fabio, self.nina, self.elisa)]
        for number, tab in enumerate(tabs):
            answer = await tab.post(f"{INBOX}/navegador", **FakeChrome(f"navegador-{number}").subscription)
            self.assertEqual(answer.status_code, 200, answer.text)

        # Três vendas abertas ao mesmo tempo. A 501 existe nas duas empresas, com o mesmo vendedor e a mesma loja.
        self.fake.put(7, order(501, 7, 101, X), order(502, 8, 102, X, OTHER))
        self.fake.put(9, order(501, 7, 101, X))
        for number, company in ((501, A), (502, A), (501, B)):
            for _ in range(2):  # cada aviso chega repetido
                self.assertEqual(await self.tell(number, f"ev-{number}", company), 204)
        await self.work(self.projection, self.new_worker())

        # Cada um vê a sua, e só a sua, na página e no navegador.
        self.assertEqual([await self.seen(tab) for tab in tabs], [["9501"], ["9502"], ["9501"]])
        self.assertEqual(await self.deliver(), 3)
        self.assertEqual({address[-1] for address, _, _ in self.chrome.sent}, {"0", "1", "2"})
        shown = {}
        for address, push, _ in self.chrome.sent:
            for number, tab in enumerate(tabs):
                answer = await tab.post(f"{INBOX}/navegador/{push}/recebimento")
                shown[address[-1], number] = answer.json()["mostrar"]
        self.assertEqual(len(shown), 9)
        self.assertEqual({pair for pair, show in shown.items() if show}, {("0", 0), ("1", 1), ("2", 2)})

        # A Central mostra as mesmas vendas: tudo para o proprietário, a unidade para o gerente, a própria para quem vende.
        for person, company, expected in (
            (ANA, A, ["9501", "9502"]),
            (HUGO, A, ["9501", "9502"]),
            (BRUNO, A, ["9502"]),
            (FABIO, A, ["9501"]),
            (DAVI, B, ["9501"]),
        ):
            board = (await (await self.page(person, company)).get(OPERATIONS)).json()
            self.assertEqual(sorted(one["numero"] for one in board["vendas"]), expected, person)

        # Reiniciar a API e o worker não perde nem repete nada.
        fabio, nina, elisa = tabs
        restarted = create_app(SETTINGS, SETTINGS_BLING, self.products, PosSettings(_env_file=None, **PUSH))
        restarted.state.database = self.database
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=restarted), base_url=BASE) as http:
            self.assertEqual(await self.seen(Browser(http, fabio.code)), ["9501"])
        self.projection = self.new_worker()
        await self.tell(501, "ev-501")
        await self.work()
        self.assertEqual((await self.evaluator.catch_up(), await self.deliver()), (0, 0))
        self.assertEqual((len(self.offered()), len(self.offered(B)), len(self.chrome.sent)), (2, 1, 3))

        # Fábio oferece, a peça entra e a venda termina. A de Nina é cancelada, e a da outra empresa segue aberta.
        for tab in tabs:
            view = (await tab.get(INBOX)).json()
            await tab.post(f"{INBOX}/vistas", ids=[one["id"] for one in view["sugestoes"]])
        [offer] = (await fabio.get(INBOX)).json()["sugestoes"]
        self.assertEqual((await fabio.post(f"{INBOX}/{offer['id']}/resposta", resposta="ja_ofereci")).status_code, 200)
        self.assertEqual((await elisa.post(f"{INBOX}/{offer['id']}/resposta", resposta="ja_ofereci")).status_code, 409)
        self.fake.put(7, order(501, 7, 101, X, Y, status=DONE), order(502, 8, 102, X, OTHER, status=12))
        for number in (501, 502):
            await self.tell(number, f"ev-{number}-fim")
        await self.work()
        self.assertEqual([await self.seen(tab) for tab in tabs], [[], [], ["9501"]])
        found = (await (await self.page(ANA)).get(f"{INBOX}/resultados")).json()
        endings = {one["venda"]: one["desfecho"] for one in found["historico"]}
        self.assertEqual(endings, {"9501": "incluida_depois", "9502": "cancelada"})
        self.assertEqual((found["totais"]["incluidas_depois"], found["totais"]["comparaveis"]), (1, 1))
        manager = (await (await self.page(BRUNO)).get(f"{INBOX}/resultados")).json()
        self.assertEqual([one["venda"] for one in manager["historico"]], ["9502"])

        # Nada foi escrito no Bling, e nenhum dado de cliente ficou guardado.
        self.assertLessEqual({tool for _, _, tool in self.fake.log}, READ_TOOLS)
        kept = self.query(
            "SELECT to_jsonb(o)::text FROM pos_orders o UNION ALL SELECT to_jsonb(e)::text FROM bling_events e"
        )
        self.assertNotIn("Cliente Fictício", json.dumps(kept, ensure_ascii=False))

    async def test_another_account_with_the_same_codes(self):
        """Um aviso ainda na fila, a empresa conecta outra conta e refaz os vínculos. O aviso antigo não vale."""
        await self.ready()
        self.fake.put(7, order(501, 7, 101, X))
        self.assertEqual(await self.tell(501, "ev-antigo"), 204)

        self.accounts[A] = 8
        self.fake.put(8, order(501, 7, 101, X), order(777, 7, 101, X))
        await self.connect(A)
        generation = self.generation()
        for store, deposit, unit in (("101", "10", DEPOSITO), ("102", "20", NORTE)):
            await self.store(store, unit, generation=generation)
            await self.store(deposit, unit, generation=generation, kind=PlaceKind.DEPOSIT)
        await self.person(FABIO, "7", generation=generation)
        await self.renew_rule(generation)
        read = len(self.fake.log)
        await self.work()
        self.assertEqual(
            (self.events()[0][1:3], self.fake.log[read:], self.offered()), (("ignored", "old_connection"), [], [])
        )

        # Com tudo refeito, uma venda da conta nova funciona, com o mesmo número da antiga.
        self.assertEqual(await self.tell(501, "ev-novo"), 204)
        await self.work()
        self.assertEqual(await self.seen(self.at(self.fabio)), ["9501"])
        self.assertEqual(
            self.value("SELECT generation FROM pos_orders WHERE id = (SELECT sale_id FROM offers)"), generation
        )

        # Outra pessoa entra no mesmo computador: a sugestão não é dela, nem a próxima venda de Fábio aparece ali.
        await self.at(self.fabio).post("/sessao/saida")
        someone = await self.page(BRUNO)
        self.assertEqual(await self.seen(someone), [])
        self.fake.put(8, order(777, 7, 101, X))
        await self.tell(777, "ev-777")
        await self.work()
        self.assertEqual(await self.seen(someone), [])
        self.assertEqual(self.query("SELECT outcome FROM offer_decisions ORDER BY id")[-1], ("no_computer",))

    async def renew_rule(self, generation: int) -> None:
        """Escolhe de novo os produtos, agora da conta nova."""
        who = identity(ANA)
        [old] = await rules.read_rules(self.database, who)
        await rules.save_draft(self.database, who, generation, old.id, old.revision, CONTENT)
        [now] = await rules.read_rules(self.database, who)
        await rules.publish(self.database, who, now.id, now.revision, now.draft.row.id)


if __name__ == "__main__":
    unittest.main()
