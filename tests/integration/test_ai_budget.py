"""O orçamento no banco: 50 pedidos juntos não passam do limite, e o que não teve fim continua contando."""

import asyncio
import unittest
import uuid

from access_support import DAVI, HUGO, identity
from app_support import app
from assistant_support import AssistantTestCase
from session_support import ANA, FABIO, A, B, approve
from sqlalchemy import text

from app.access.context import company_transaction
from app.assistant import streaming
from app.assistant.catalog import CATALOG
from app.assistant.contracts import Ended, Finish, TextDelta
from app.assistant.contracts import Usage as Counted
from app.assistant.engine import ChatAssistant
from app.assistant.ledger import REFUSALS, Feature, spending
from app.assistant.retention import lose_usage
from app.assistant.simulated import SimulatedProvider
from app.assistant.streaming import AnswerFailed, Failure
from app.config import WorkerDatabase
from app.database.errors import DatabaseFailure

MODEL = CATALOG["simulado"]
SECRET = "Segredoirrepetivel"
KNOWN = Counted(1, 0, 0)  # custa 1.000


class Unfinished(SimulatedProvider):
    def __init__(self) -> None:
        super().__init__()
        self.go = asyncio.Event()

    async def stream(self, model, prompt, *, seconds):
        yield TextDelta("Olá. Vou")  # só uma frase inteira aparece
        await self.go.wait()
        yield Ended(Finish.COMPLETE, KNOWN)


class BudgetTestCase(AssistantTestCase):
    async def spend(self, amount: int = 1000, who=None, origin=None, usage=None, free=False) -> str | None:
        """O motivo da recusa, ou None se a chamada aconteceu."""
        origin = origin or uuid.uuid4()
        try:
            async with spending(
                self.database, who or self.who, Feature.CONVERSATION, origin, MODEL, amount, 30
            ) as spent:
                spent.usage, spent.free = usage, free
        except AnswerFailed as failed:
            return failed.shown
        return None

    def book(self, columns: str = "state, counted", company=A) -> list[tuple]:
        return self.query(f"SELECT {columns} FROM ai_usage WHERE company_id = %s ORDER BY created_at, id", company)  # noqa: S608


class ReservationTests(BudgetTestCase):
    async def test_fifty_at_once_never_pass_the_limit(self):
        people = [identity(person) for person in (ANA, FABIO, HUGO)]
        approve(self, A, question_limit=1000, person_day_limit=7000, company_day_limit=16_000)
        found = await asyncio.gather(*(self.spend(who=people[number % 3]) for number in range(50)))
        self.assertEqual(found.count(None), 16)
        self.assertEqual(self.value("SELECT sum(counted) FROM ai_usage"), 16_000)
        self.assertLessEqual({one for one in found if one}, {REFUSALS["person_day"], REFUSALS["company_day"]})
        for (total,) in self.query("SELECT sum(counted) FROM ai_usage GROUP BY user_id"):
            self.assertLessEqual(total, 7000)

    async def test_each_limit_says_which_one_it_is(self):
        origin = uuid.uuid4()
        for limits, amount, reason in (
            ({"question_limit": 1500}, 1000, "question"),
            ({"question_limit": 1500, "person_day_limit": 1500}, 1000, "person_day"),
            ({"person_minute_calls": 1}, 1, "rate"),
        ):
            with self.subTest(reason=reason, limits=limits):
                self.query("DELETE FROM ai_usage")
                approve(self, A, **limits)
                self.assertIsNone(await self.spend(1000, origin=origin))
                again = origin if reason == "question" else None
                self.assertEqual(await self.spend(amount, origin=again), REFUSALS[reason])
        # A empresa enche com o uso de outra pessoa.
        approve(self, A, question_limit=1500, person_day_limit=1500, company_day_limit=1500)
        self.query("DELETE FROM ai_usage")
        self.assertIsNone(await self.spend(who=identity(FABIO)))
        self.assertEqual(await self.spend(), REFUSALS["company_day"])
        self.query("UPDATE ai_usage SET created_at = created_at - interval '2 days'")
        self.assertIsNone(await self.spend())  # saiu das últimas 24 horas
        approve(self, A, question_limit=1500, person_day_limit=1500, company_day_limit=1500, company_month_limit=2500)
        self.query("UPDATE ai_usage SET created_at = created_at - interval '2 days'")
        self.assertEqual(await self.spend(), REFUSALS["company_month"])
        self.query("UPDATE ai_usage SET created_at = created_at - interval '31 days'")
        self.assertIsNone(await self.spend())

    async def test_one_company_does_not_spend_the_other_s(self):
        for company in (A, B):
            approve(self, company, question_limit=1000, person_day_limit=1000, company_day_limit=1000)
        self.assertIsNone(await self.spend())
        self.assertEqual(await self.spend(), REFUSALS["person_day"])
        self.assertIsNone(await self.spend(who=identity(DAVI, B)))
        self.assertEqual(await self.spend(who=identity(FABIO, B)), REFUSALS["company_day"])

    async def test_what_is_known_replaces_the_reservation(self):
        approve(self, A)
        for usage, free, expected in (
            (KNOWN, False, ("settled", 1000)),
            (None, False, ("unknown", 5000)),  # sem contagem, a reserva inteira
            (Counted(1, None, None), False, ("unknown", 5000)),
            (None, True, ("released", 0)),
            (Counted(0, 0, 0), False, ("settled", 0)),
        ):
            self.query("DELETE FROM ai_usage")
            await self.spend(5000, usage=usage, free=free)
            self.assertEqual(self.book(), [expected])

    async def test_settling_again_changes_nothing_and_a_late_count_still_enters(self):
        approve(self, A)
        await self.spend(5000)
        (found,) = self.query("SELECT id FROM ai_usage")
        settle = text("SELECT settle_ai_usage(:id, 'settled', :cost, 1, 1, 0, false)")
        for who, cost, changed, counted in (
            (identity(FABIO), 7, False, 5000),  # de outra pessoa
            (identity(DAVI, B), 7, False, 5000),  # de outra empresa
            (self.who, 700, True, 700),  # o provedor informou depois
            (self.who, 9, False, 700),
        ):
            async with company_transaction(self.database, who) as operation:
                self.assertIs(await operation.session.scalar(settle, {"id": found[0], "cost": cost}), changed)
            self.assertEqual(self.book("counted"), [(counted,)])

    async def test_the_same_reservation_never_counts_twice(self):
        approve(self, A)
        reserve = text(
            "SELECT reserve_ai_usage(:id, 'question', :id, :id, 'simulado', 'simulado', 'simulado-1',"
            " true, :amount, 30)"
        )
        same = uuid.uuid4()
        for amount, works in ((1000, True), (1000, False), (0, False), (None, False), (-5, False)):
            identifier = same if amount == 1000 else uuid.uuid4()
            if works:
                async with company_transaction(self.database, self.who) as operation:
                    self.assertIsNone(await operation.session.scalar(reserve, {"id": identifier, "amount": amount}))
                continue
            with self.subTest(amount=amount), self.assertRaises(DatabaseFailure):
                async with company_transaction(self.database, self.who) as operation:
                    await operation.session.execute(reserve, {"id": identifier, "amount": amount})
        self.assertEqual(self.book(), [("reserved", 1000)])

    async def test_a_call_that_never_ended_is_marked_and_keeps_counting(self):
        approve(self, A, question_limit=1000, person_day_limit=1000)
        with self.assertRaises(KeyboardInterrupt):  # o processo caiu antes de acertar
            async with spending(self.database, self.who, Feature.QUESTION, uuid.uuid4(), MODEL, 1000, 30):
                raise KeyboardInterrupt
        self.query("UPDATE ai_usage SET state = 'reserved', ended_at = NULL")
        worker = self.open(WorkerDatabase)
        self.assertEqual(await lose_usage(worker), 0)  # ainda no prazo
        self.query("UPDATE ai_usage SET expires_at = now() - interval '1 second'")
        self.assertEqual((await lose_usage(worker), await lose_usage(worker)), (1, 0))
        self.assertEqual(self.book(), [("unknown", 1000)])
        self.assertEqual(await self.spend(), REFUSALS["person_day"])

    async def test_a_lower_limit_and_the_switch_act_on_the_next_call(self):
        approve(self, A)
        self.assertIsNone(await self.spend())
        approve(self, A, question_limit=500, person_day_limit=500)
        self.assertEqual(await self.spend(400), REFUSALS["person_day"])
        for change in ({"enabled": False}, {"models": "simulado-reserva"}):
            models = [change.pop("models")] if "models" in change else []
            approve(self, A, *models, **change)
            with self.assertRaises(AnswerFailed) as raised:
                async with spending(self.database, self.who, Feature.QUESTION, uuid.uuid4(), MODEL, 1, 30):
                    self.fail("a chamada não podia acontecer")
            self.assertEqual(raised.exception.failure, Failure.OFF)

    async def test_who_lost_the_access_meanwhile_leaves_the_reservation(self):
        approve(self, A)
        who = identity(FABIO)
        async with spending(self.database, who, Feature.QUESTION, uuid.uuid4(), MODEL, 1000, 30) as spent:
            spent.usage = KNOWN
            self.query(
                "UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s AND company_id = %s", FABIO, A
            )
        self.assertEqual(self.book(), [("reserved", 1000)])


class UsageTests(BudgetTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.provider = SimulatedProvider()
        self.replace(app.state, "assistant", ChatAssistant([self.provider]))

    async def test_a_question_is_counted_without_its_text(self):
        approve(self, A)
        conversation = await self.new()
        await self.ask(conversation, f"Oi, {SECRET}").rest()
        ((state, feature, cost, reserved, tokens),) = self.book("state, feature, cost, reserved, input_tokens")
        self.assertEqual((state, feature, 0 < cost < reserved, tokens > 0), ("settled", "conversation", True, True))
        self.assertNotIn(SECRET, str(self.query("SELECT ai_usage::text FROM ai_usage")))
        # Apagar a conversa não apaga o que ela gastou.
        self.assertEqual((await self.ana.post(f"/conversas/{conversation}/exclusao")).status_code, 200)
        found = (await self.ana.get("/assistente/consumo")).json()
        self.assertEqual((found["dia"]["chamadas"], found["dia"]["sem_contagem"]), (1, 0))
        self.assertEqual(found["dia"], found["mes"])
        self.assertEqual([one["nome"] for one in found["modelos"]], ["Simulado"])
        self.assertEqual(len(found["pessoas"]), 1)

    async def test_stopping_in_the_middle_keeps_the_whole_reservation(self):
        self.replace(app.state, "assistant", ChatAssistant([Unfinished()]))
        approve(self, A)
        conversation = await self.new()
        reading = self.ask(conversation)
        for _ in range(2):
            await reading.event()
        answer = (await self.last(conversation))["id"]
        await self.ana.post(f"/conversas/respostas/{answer}/parada")
        await reading.rest()
        await streaming.settled()
        self.assertEqual(self.book("state, counted = reserved"), [("unknown", True)])

    async def test_without_room_the_question_is_not_sent(self):
        approve(self, A, question_limit=1, person_day_limit=1)
        conversation = await self.new()
        (_, end) = (await self.ask(conversation).rest())[-1]
        self.assertEqual((end["situacao"]["falha"], end["mensagem"]), ("orcamento", REFUSALS["question"]))
        self.assertEqual(self.book(), [])

    async def test_only_the_owner_reads_the_usage(self):
        approve(self, A)
        await self.spend(usage=KNOWN)
        for person in (HUGO, FABIO):
            tab = await self.signed_in(person, A)
            self.assertEqual((await tab.get("/assistente/consumo")).status_code, 403)
            async with company_transaction(self.database, identity(person)) as operation:
                self.assertEqual(await operation.session.scalar(text("SELECT count(*) FROM ai_usage")), 0)
        davi = await self.signed_in(DAVI, B)
        found = (await davi.get("/assistente/consumo")).json()
        self.assertEqual((found["mes"]["chamadas"], found["pessoas"], found["limites"]), (0, [], None))

    async def test_the_old_chat_obeys_the_same_switch(self):
        answer = await self.ana.post("/chat", mensagem="Quais pedidos entre 1 e 7 de dezembro de 2026?")
        self.assertIn(answer.status_code, (409, 503))  # 503 sem uma chave; nunca uma chamada
        self.assertEqual(self.book(), [])


if __name__ == "__main__":
    unittest.main()
