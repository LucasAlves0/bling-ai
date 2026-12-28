"""Os controles da empresa, com o banco real: desligar cancela o que esperava, e ligar de novo não o traz de volta."""

import asyncio
import unittest
import uuid
from unittest.mock import patch

from access_support import BRUNO, DAVI, HUGO
from app_support import app
from assistant_support import Reading
from session_support import ANA, FABIO, A, B, approve
from sqlalchemy import text
from store_support import StoreTestCase, X, order
from test_ai_budget import Unfinished
from test_links import DEPOSITO
from test_offer_inbox import InboxTestCase
from test_session_routes import Browser

from app.access.links import PlaceKind
from app.assistant import streaming
from app.assistant.engine import ChatAssistant
from app.config import WorkerDatabase
from app.database.errors import DatabaseFailure
from app.insights.alerts import evaluate
from app.offers.settings import Mode

CONTROLS = "/painel/controles"
ALERTS = "/painel/alertas"


async def press(case, tab, path: str, **body) -> dict:
    answer = await tab.post(path, **body)
    case.assertEqual(answer.status_code, 200, f"{path}: {answer.text}")
    return answer.json()


async def switches(case, tab) -> dict[str, bool]:
    return {one["id"]: one["ligado"] for one in (await tab.get(CONTROLS)).json()["controles"]}


class TogetherTests(StoreTestCase):
    """Tudo de verdade: conexão, fila, worker e rotas. O Bling e o modelo são simulados."""

    async def alerts(self, tab) -> list[str]:
        return [one["numero"] for one in (await tab.get(ALERTS)).json()["alertas"]]

    async def offers(self, tab) -> list[str]:
        return [one["venda"] for one in (await tab.get("/sugestoes")).json()["sugestoes"]]

    async def test_each_switch_ends_what_was_waiting_and_coming_back_starts_from_zero(self):
        provider, worker = Unfinished(), self.open(WorkerDatabase)
        changed = patch.object(app.state, "assistant", ChatAssistant([provider]))
        changed.start()
        self.addCleanup(changed.stop)
        self.addAsyncCleanup(streaming.settled)
        await self.store()
        await self.store("10", DEPOSITO, kind=PlaceKind.DEPOSIT)
        self.stocked("10")
        await self.rule()
        await self.turn(Mode.LIVE)
        seller = Browser(self.http, (await self.seat(FABIO, DEPOSITO, 7, 101)).session)
        ana = await self.page(ANA)
        approve(self, A)
        wanted = {"tipo": "nova_venda", "titulo": "Venda nova", "para": ["proprietario"], "intervalo_minutos": 0}
        version = (await press(self, ana, f"{ALERTS}/regras", **wanted))["versao"]
        await press(self, ana, f"{ALERTS}/regras/simulacao", versao=version)
        await press(self, ana, f"{ALERTS}/regras/ativacao", versao=version)
        await press(self, ana, f"{ALERTS}/ligacao", ligados=True)
        self.assertEqual(set((await switches(self, ana)).values()), {True})

        # Uma coisa de cada tipo em andamento, e um aviso do Bling que ainda ninguém leu.
        self.fake.put(7, order(501, 7, 101, X), order(502, 7, 101, X))
        await self.tell(501, "ev-501")
        await self.work()
        await evaluate(worker)
        self.assertEqual((await self.offers(seller), await self.alerts(ana)), (["9501"], ["9501"]))
        conversation = (await press(self, ana, "/conversas", chave=str(uuid.uuid4())))["id"]
        body = {"chave": str(uuid.uuid4()), "mensagem": "Oi"}
        reading = Reading(ana.code, f"/conversas/{conversation}/perguntas", body)
        self.assertEqual([(await reading.event())[0] for _ in range(2)], ["inicio", "texto"])
        await self.tell(502, "ev-502")
        read = len(self.fake.log)

        await press(self, ana, "/sugestoes/modo", modo="off")
        await press(self, ana, "/assistente/desligamento")
        await press(self, ana, f"{ALERTS}/ligacao", ligados=False)
        await press(self, ana, "/auth/bling/disconnect")
        self.assertEqual(set((await switches(self, ana)).values()), {False})
        self.assertEqual((await self.offers(seller), await self.alerts(ana)), ([], []))
        provider.go.set()
        (_, end) = (await reading.rest())[-1]
        self.assertIsNone(end["situacao"]["texto"])
        await self.work()
        await evaluate(worker)
        self.assertEqual(len(self.fake.log), read)  # nada foi consultado depois de desligar

        # Tudo ligado de novo, na mesma conta e com uma autorização nova.
        await self.connect(A)
        await self.turn(Mode.LIVE)
        approve(self, A)
        await press(self, ana, f"{ALERTS}/ligacao", ligados=True)
        self.assertEqual(set((await switches(self, ana)).values()), {True})
        await self.work()
        await evaluate(worker)
        self.assertEqual((len(self.fake.log), await self.offers(seller), await self.alerts(ana)), (read, [], []))
        last = (await ana.get(f"/conversas/{conversation}")).json()["perguntas"][-1]["resposta"]
        self.assertEqual(last["estado"], "interrompida")


class ScreenTests(InboxTestCase):
    async def seen(self, person=ANA, company=A) -> dict:
        answer = await (await self.tab(person, company)).get(CONTROLS)
        self.assertEqual(answer.status_code, 200, answer.text)
        return answer.json()

    async def test_the_events_stop_once_and_the_door_closes(self):
        self.serve(events=True)
        ana = await self.tab()
        self.assertTrue((await switches(self, ana))["avisos"])
        both = await asyncio.gather(*(ana.post(f"{CONTROLS}/avisos/desligamento") for _ in range(2)))
        self.assertEqual(sorted(one.status_code for one in both), [200, 409])
        self.assertFalse((await switches(self, ana))["avisos"])
        self.assertEqual(await self.send(), 401)
        self.mine = await self.source()  # a porta nova é outra, e a de antes continua fechada
        self.assertTrue((await switches(self, ana))["avisos"])

    async def test_counts_without_names_or_conversations(self):
        ana, hugo = await self.tab(), await self.tab(HUGO)
        for _ in range(2):
            await hugo.post("/sugestoes/modo", modo="off")  # recusado: é do proprietário
        await press(self, ana, "/sugestoes/modo", modo="off")
        answer = await ana.get(CONTROLS)
        view = answer.json()
        (tally,) = [one for one in view["trilha"] if one["acao"] == "offer_settings.changed"]
        self.assertEqual((tally["feitas"], tally["falhas"]), (1, 0))
        self.assertGreaterEqual(view["sessoes"]["abertas"], view["sessoes"]["pessoas"])
        self.assertGreaterEqual(view["sessoes"]["pessoas"], 2)
        for private in ("Ana", "Hugo", "@demo.example", str(ANA), ana.code):
            self.assertNotIn(private, answer.text)
        before = view["sessoes"]["abertas"]
        self.query(
            "UPDATE sessions SET created_at = now() - interval '2 hours', password_confirmed_at = now() - interval "
            "'119 minutes', factor_confirmed_at = NULL, last_activity_at = now() - interval '61 minutes', "
            "expires_at = now() + interval '1 hour' WHERE user_id = %s",
            HUGO,
        )
        self.assertLess((await ana.get(CONTROLS)).json()["sessoes"]["abertas"], before)

    async def test_who_sees_and_who_can(self):
        can = {one["id"]: one["pode_desligar"] for one in (await self.seen())["controles"]}
        self.assertEqual(set(can.values()), {True})
        can = {one["id"]: one["pode_desligar"] for one in (await self.seen(HUGO))["controles"]}
        self.assertEqual({name for name, may in can.items() if may}, {"bling"})  # o único que não é só do proprietário
        for person in (BRUNO, FABIO):
            self.assertEqual((await (await self.tab(person)).get(CONTROLS)).status_code, 403)
        for person in (HUGO, BRUNO, FABIO):
            tab = await self.tab(person)
            self.assertEqual((await tab.post(f"{CONTROLS}/avisos/desligamento")).status_code, 403)
        # A outra empresa vê a si mesma, e desligar o que ela não tem não mexe nesta.
        other = await self.tab(DAVI, B)
        trail = {one["acao"] for one in (await other.get(CONTROLS)).json()["trilha"]}
        self.assertNotIn("event_source.registered", trail)
        self.assertEqual((await other.post(f"{CONTROLS}/avisos/desligamento")).status_code, 409)
        self.assertEqual(self.value("SELECT count(*) FROM bling_event_sources WHERE ended_at IS NULL"), 1)

    async def test_the_database_refuses_without_the_application(self):
        for person, company in ((BRUNO, A), (FABIO, A), (HUGO, B), (None, None)):
            with self.subTest(person=person, company=company), self.assertRaises(DatabaseFailure):
                async with self.raw(person, company) as session:
                    await session.execute(text("SELECT * FROM company_sessions()"))


if __name__ == "__main__":
    unittest.main()
