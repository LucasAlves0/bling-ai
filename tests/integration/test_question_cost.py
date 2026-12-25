"""O limite é da pergunta, e não de cada tentativa (D11-02). Um uso que não fecha nunca vira economia (D11-03)."""

import asyncio
import unittest
import uuid

from access_support import identity
from app_support import app
from assistant_support import Reading
from session_support import FABIO, A, approve
from sqlalchemy import text
from test_ai_budget import KNOWN, MODEL, BudgetTestCase

from app.access.context import company_transaction
from app.assistant import streaming
from app.assistant.contracts import Ended, Fault, Finish, ProviderFailed, TextDelta
from app.assistant.contracts import Usage as Counted
from app.assistant.engine import ChatAssistant
from app.assistant.ledger import REFUSALS, Feature, spending
from app.assistant.retention import lose_usage
from app.assistant.simulated import SimulatedProvider
from app.config import WorkerDatabase

ROOMY = {"person_day_limit": 10**9, "company_day_limit": 10**9, "company_month_limit": 10**9}


class Failing(SimulatedProvider):
    """Falha `failures` vezes depois de já ter começado: ninguém sabe quanto custou."""

    def __init__(self, failures: int, charged: bool | None = None) -> None:
        super().__init__()
        self.failures, self.charged, self.calls = failures, charged, 0

    async def stream(self, model, prompt, *, seconds):
        self.calls += 1
        if self.calls <= self.failures:
            raise ProviderFailed(Fault.TIMEOUT, charged=self.charged)
        yield TextDelta("Pronto.")
        yield Ended(Finish.COMPLETE, Counted(1, 1, 0))


class TaskTests(BudgetTestCase):
    def provide(self, *providers) -> None:
        self.replace(app.state, "assistant", ChatAssistant(providers))

    async def one_call(self) -> int:
        """Quanto uma chamada desta pergunta reserva."""
        self.provide(Failing(0))
        approve(self, A, question_limit=10**9, **ROOMY)
        await self.ask(await self.new()).rest()
        reserved = self.value("SELECT reserved FROM ai_usage")
        self.query("DELETE FROM ai_usage")
        return reserved

    async def again(self, conversation: str) -> tuple[str, dict]:
        turn = (await self.view(conversation))["perguntas"][-1]
        path = f"/conversas/{conversation}/perguntas/{turn['id']}/tentativa"
        return (await Reading(self.ana.code, path, {"tentativa": turn["resposta"]["tentativa"]}).rest())[-1]

    async def test_trying_again_adds_to_the_same_limit(self):
        reserved = await self.one_call()
        approve(self, A, question_limit=reserved * 5 // 2, **ROOMY)  # cabem duas chamadas, e não três
        provider = Failing(9)
        self.provide(provider)
        conversation = await self.new()
        await self.ask(conversation).rest()
        ends = [(await self.again(conversation))[1] for _ in range(3)]
        self.assertEqual([one["situacao"]["falha"] for one in ends], ["demorou", "orcamento", "orcamento"])
        self.assertEqual((ends[-1]["mensagem"], provider.calls), (REFUSALS["question"], 2))
        rows = self.book("origin_id, attempt_id, counted")
        self.assertEqual((len({one[0] for one in rows}), len({one[1] for one in rows})), (1, 2))
        self.assertEqual([one[2] for one in rows], [reserved] * 2)
        # Tempo não devolve o limite, e outra pergunta tem o dela.
        self.query("UPDATE ai_usage SET created_at = created_at - interval '31 days'")
        self.assertEqual((await self.again(conversation))[1]["situacao"]["falha"], "orcamento")
        await self.ask(await self.new()).rest()
        self.assertEqual(provider.calls, 3)

    async def test_a_passing_question_too(self):
        reserved = await self.one_call()
        approve(self, A, question_limit=reserved * 3 // 2, **ROOMY)
        provider = Failing(9)
        self.provide(provider)

        async def asked(key) -> str:
            body = {"mensagem": "Oi", "chave": str(key)}
            end = (await Reading(self.ana.code, "/conversa-temporaria", body).rest())[-1][1]
            return end["situacao"]["falha"]

        first = uuid.uuid4()
        found = [await asked(first), await asked(first), await asked(uuid.uuid4())]
        self.assertEqual((found, provider.calls), (["demorou", "orcamento", "demorou"], 2))

    async def test_another_model_is_the_same_question(self):
        """O primeiro recusou sem cobrar: não conta. O segundo entra na mesma pergunta e na mesma tentativa."""
        reserved = await self.one_call()
        second = Failing(9)
        second.name = "simulado-b"
        self.provide(Failing(9, charged=False), second)
        approve(self, A, "simulado", "simulado-reserva", fallback=True, question_limit=reserved * 3 // 2, **ROOMY)
        conversation = await self.new()
        await self.ask(conversation).rest()
        rows = self.book("origin_id, attempt_id, model, state")
        self.assertEqual(len({one[:2] for one in rows}), 1)
        self.assertEqual([one[2:] for one in rows], [("simulado", "released"), ("simulado-reserva", "unknown")])
        self.assertEqual((await self.again(conversation))[1]["situacao"]["falha"], "orcamento")
        self.assertEqual(second.calls, 1)

    async def test_fifty_tries_in_two_processes_fit_in_one_limit(self):
        approve(self, A, question_limit=7000, **ROOMY)
        self.query("UPDATE assistant_settings SET person_minute_calls = 60")
        question, other = uuid.uuid4(), self.open()

        async def spend(database, who=self.who) -> bool:
            try:
                async with spending(database, who, Feature.CONVERSATION, question, MODEL, 1000, 30):
                    return True  # sem contagem: vale a reserva inteira
            except streaming.AnswerFailed:
                return False

        found = await asyncio.gather(*(spend((self.database, other)[number % 2]) for number in range(50)))
        self.assertEqual((sum(found), self.value("SELECT sum(counted) FROM ai_usage")), (7, 7000))
        # Uma chave repetida por outra pessoa não gasta o limite desta.
        self.assertTrue(await spend(self.database, identity(FABIO)))


class SettlementTests(BudgetTestCase):
    async def test_a_cost_above_the_reservation_enters_whole(self):
        approve(self, A, question_limit=4000, person_day_limit=4000)
        with self.assertLogs("uvicorn.error", "WARNING") as logs:
            self.assertIsNone(await self.spend(1000, usage=Counted(5, 0, 0)))  # custou 5.000
        self.assertEqual(self.book("state, cost, counted, mismatch"), [("settled", 5000, 5000, "over_reserve")])
        self.assertNotRegex(logs.output[0], r"\d")  # nenhum valor, e nenhum identificador
        self.assertEqual(await self.spend(1), REFUSALS["person_day"])
        approve(self, A)  # limites que a tela consegue mostrar
        seen = (await self.ana.get("/assistente/consumo")).json()["dia"]
        self.assertEqual((seen["acima_da_reserva"], seen["contagem_invalida"], seen["sem_contagem"]), (1, 0, 0))
        self.assertEqual(float(seen["estimado"]), 5e-6)
        panel = (await self.ana.get("/painel/uso")).json()["total"]
        self.assertEqual((panel["acima_da_reserva"], panel["contagem_invalida"]), (1, 0))

    async def test_an_impossible_count_leaves_the_reservation(self):
        approve(self, A)
        for numbers in ((-5, 0, 0), (5, -1, 0), (1, 1, 9), (1, 1, -9), (10**12, 1, 0)):
            with self.subTest(numbers=numbers), self.assertLogs("uvicorn.error", "WARNING"):
                self.query("DELETE FROM ai_usage")
                await self.spend(1000, usage=Counted(*numbers))
                found = self.book("state, counted, cost, input_tokens, output_tokens, cached_tokens, mismatch")
                self.assertEqual(found, [("unknown", 1000, None, None, None, None, "inconsistent")])
        seen = (await self.ana.get("/assistente/consumo")).json()["dia"]
        self.assertEqual((seen["sem_contagem"], seen["contagem_invalida"], float(seen["estimado"])), (1, 1, 0))

    async def test_zero_is_a_count_only_when_nothing_came(self):
        class Zero(SimulatedProvider):
            async def stream(self, model, prompt, *, seconds):
                yield TextDelta("Pronto.")
                yield Ended(Finish.COMPLETE, Counted(0, 0, 0))

        approve(self, A)
        await self.spend(1000, usage=Counted(0, 0, 0))
        self.replace(app.state, "assistant", ChatAssistant([Zero()]))
        with self.assertLogs("uvicorn.error", "WARNING"):
            await self.ask(await self.new()).rest()
        found = self.book("state, counted = 0, counted = reserved, mismatch")
        self.assertEqual(found, [("settled", True, False, None), ("unknown", False, True, "inconsistent")])

    async def test_settling_waits_for_whoever_is_reserving(self):
        """A reserva soma tudo com a linha da empresa travada. Um acerto no meio mudaria a soma depois de lida."""
        approve(self, A)
        async with company_transaction(self.database, self.who) as operation:
            reserve = "SELECT reserve_ai_usage(:id, 'question', :id, :id, 'simulado', 'simulado', '1', true, 9000, 30)"
            await operation.session.execute(text(reserve), {"id": (call := uuid.uuid4())})
        settle = "SELECT settle_ai_usage(:id, 'settled', 100, 1, 1, 0, false)"

        async def settled() -> bool:
            async with company_transaction(self.database, self.who) as operation:
                return await operation.session.scalar(text(settle), {"id": call})

        async with company_transaction(self.database, self.who) as operation:
            another = {"id": uuid.uuid4()}
            await operation.session.execute(text(reserve), another)
            waiting = asyncio.create_task(settled())
            while not self.value("SELECT count(*) FROM pg_locks WHERE NOT granted"):
                self.assertFalse(waiting.done())
                await asyncio.sleep(0)
        self.assertTrue(await waiting)
        self.assertEqual(sorted(self.book()), [("reserved", 9000), ("settled", 100)])

    async def test_a_policy_changed_meanwhile_does_not_change_the_bill(self):
        approve(self, A)
        async with spending(self.database, self.who, Feature.QUESTION, uuid.uuid4(), MODEL, 5000, 30) as spent:
            approve(self, A, "simulado-reserva", question_limit=1, person_day_limit=1, enabled=False)
            spent.usage = KNOWN
        self.assertEqual(self.book("state, cost, price_version"), [("settled", 1000, MODEL.price.version)])

    async def test_a_count_after_the_deadline_replaces_the_reservation_once(self):
        approve(self, A)
        async with spending(self.database, self.who, Feature.QUESTION, uuid.uuid4(), MODEL, 5000, 30) as spent:
            self.query("UPDATE ai_usage SET expires_at = now() - interval '1 second'")
            self.assertEqual(await lose_usage(self.open(WorkerDatabase)), 1)
            self.assertEqual(self.book(), [("unknown", 5000)])
            spent.usage = KNOWN
        self.assertEqual(self.book(), [("settled", 1000)])

    async def test_a_cancelled_call_keeps_the_reservation(self):
        approve(self, A)
        inside = asyncio.Event()

        async def call() -> None:
            async with spending(self.database, self.who, Feature.QUESTION, uuid.uuid4(), MODEL, 5000, 30):
                inside.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(call())
        await inside.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.book(), [("unknown", 5000)])


if __name__ == "__main__":
    unittest.main()
