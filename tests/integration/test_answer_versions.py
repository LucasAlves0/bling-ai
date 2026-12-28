"""Outra versão de uma resposta pronta (#197): só com um pedido, sem tocar na anterior e com o acesso de agora."""

import asyncio
import unittest
import uuid

from access_support import DAVI
from assistant_support import AssistantTestCase, Reading
from session_support import ANA, FABIO, A, B
from test_answers_about_the_store import AnswerTestCase
from test_session_routes import Browser

from app.access.permissions import Permission
from app.assistant import conversations as store
from app.assistant import streaming
from app.assistant.conversations import Kind, Whole
from app.assistant.streaming import AnswerFailed, Failure


def said(text: str, **more) -> list:
    return [Whole(Kind.GENERAL, text, **more)]


class VersionTests(AssistantTestCase):
    async def first(self, text: str = "Um", tab: Browser | None = None, **more) -> None:
        self.assistant.script = said(text, **more)
        self.page_of = tab or self.ana
        self.conversation = await self.new(self.page_of)
        begun = (await self.ask(self.conversation, tab=self.page_of).rest())[0][1]
        self.path = f"/conversas/{self.conversation}/perguntas/{begun['pergunta']}"

    async def again(self, script: list, attempt: int):
        self.assistant.script = script
        body = {"tentativa": attempt, "outra_versao": True}
        return await Reading(self.page_of.code, f"{self.path}/tentativa", body).rest()

    def role(self, name: str) -> None:
        self.query(
            "UPDATE company_memberships SET role = %s, updated_at = clock_timestamp() "
            "WHERE user_id = %s AND company_id = %s",
            name, FABIO, A,
        )  # fmt: skip

    async def turn(self) -> dict:
        return (await self.view(self.conversation, self.page_of))["perguntas"][-1]

    async def shows(self, text: str | None, versions: list[int], pending: str | None = None) -> None:
        turn = await self.turn()
        now = turn["pendente"] and turn["pendente"]["estado"]
        self.assertEqual((turn["resposta"]["texto"], turn["versoes"], now), (text, versions, pending))

    async def test_each_one_is_kept_and_the_chosen_one_is_what_counts(self):
        await self.first()
        before = self.query("SELECT * FROM chat_answers")
        self.refused(await self.ana.post(f"{self.path}/tentativa", tentativa=1), 409, "nao_se_aplica")  # sem pedir
        await self.again(said("Dois"), 1)
        await self.shows("Dois", [1, 2])
        self.assertEqual(self.query("SELECT * FROM chat_answers WHERE attempt = 1"), before)
        chosen = await self.ana.post(f"{self.path}/versao", tentativa=1)
        self.assertEqual((chosen.status_code, chosen.json()["resposta"]["texto"]), (200, "Um"))
        await self.shows("Um", [1, 2])
        opened = await store.opened(self.database, self.who, uuid.UUID(self.conversation))
        self.assertEqual(opened.turns[-1].answer.body, "Um")  # é daqui que a próxima pergunta parte
        await self.again([AnswerFailed(Failure.UNREACHABLE)], 2)
        await self.shows("Um", [1, 2], "falhou")  # a que falhou não toma o lugar da escolhida
        await self.again(said("Quatro"), 3)
        await self.shows("Quatro", [1, 2, 4])
        for attempt in (3, 9):  # não terminou, ou não existe
            self.refused(await self.ana.post(f"{self.path}/versao", tentativa=attempt), 404, "nao_se_aplica")

    async def test_two_clicks_make_one(self):
        await self.first()
        calls = self.assistant.calls
        self.assistant.script = said("Dois")
        body = {"tentativa": 1, "outra_versao": True}
        both = [Reading(self.ana.code, f"{self.path}/tentativa", body) for _ in range(2)]
        await asyncio.gather(*(one.rest() for one in both))
        self.assertEqual(self.assistant.calls, calls + 1)
        await self.shows("Dois", [1, 2])

    async def test_stopping_or_leaving_keeps_the_one_before(self):
        await self.first()
        for attempt, leaves in ((1, False), (2, True)):
            reached, free = asyncio.Event(), asyncio.Event()

            async def waiting(reached=reached, free=free) -> None:
                reached.set()
                await free.wait()

            self.assistant.script = [waiting, *said("Nunca")]
            reading = Reading(self.ana.code, f"{self.path}/tentativa", {"tentativa": attempt, "outra_versao": True})
            _, begun = await reading.event()
            await reached.wait()
            await self.shows("Um", [1], "escrevendo")
            if leaves:
                await reading.leave()
            else:
                await self.ana.post(f"/conversas/respostas/{begun['resposta']}/parada")
                free.set()
                await reading.rest()
            await streaming.settled()
            turn = await self.turn()
            self.assertEqual((turn["resposta"]["texto"], turn["versoes"]), ("Um", [1]))
            self.assertNotIn("Nunca", str(self.query("SELECT body FROM chat_answers")))

    async def test_erasing_the_conversation_ends_the_new_one(self):
        await self.first()

        async def erased() -> None:
            await self.ana.post(f"/conversas/{self.conversation}/exclusao")

        await self.again([erased, *said("Nunca")], 1)
        await streaming.settled()
        self.assertEqual(self.query("SELECT 1 FROM chat_answers"), [])
        self.refused(await self.ana.post(f"{self.path}/versao", tentativa=1), 404, "nao_se_aplica")

    async def test_a_lost_access_hides_that_version_only(self):
        self.role("admin")
        await self.first("Total secreto", await self.signed_in(FABIO, A), needs=Permission.VIEW_REVENUE)
        await self.shows("Total secreto", [1])
        self.role("seller")
        fabio = self.page_of = await self.signed_in(FABIO, A)
        await self.shows(None, [1])  # quem não vê o faturamento não relê esta
        await self.again(said("Geral"), 1)
        await self.shows("Geral", [1, 2])
        chosen = (await fabio.post(f"{self.path}/versao", tentativa=1)).json()
        self.assertEqual((chosen["resposta"]["texto"], chosen["resposta"]["retida"]), (None, True))

    async def test_nobody_else_chooses_or_makes_a_version(self):
        await self.first()
        for person, company in ((FABIO, A), (DAVI, B)):
            other = await self.signed_in(person, company)
            for name, body in (("versao", {}), ("tentativa", {"outra_versao": True})):
                self.refused(await other.post(f"{self.path}/{name}", tentativa=1, **body), 404, "nao_se_aplica")

    async def test_what_cannot_have_another_version(self):
        await self.first(detail={"anexos": [str(uuid.uuid4())]})  # o arquivo já não existe
        again = {"tentativa": 1, "outra_versao": True}
        refused = await self.ana.post(f"{self.path}/tentativa", **again)
        self.refused(refused, 409, "nao_se_aplica")
        self.assertIn("arquivo", refused.json()["detail"])
        await self.first()
        await self.ask(self.conversation, "Outra pergunta").rest()
        self.refused(await self.ana.post(f"{self.path}/tentativa", **again), 409, "nao_se_aplica")  # não é a última
        await self.first()
        self.replace(store, "MAX_VERSIONS", 1)
        self.refused(await self.ana.post(f"{self.path}/tentativa", **again), 409, "nao_se_aplica")

    async def test_the_database_changes_only_the_choice(self):
        await self.first()
        for change in ("body = 'Outra'", "number = 9"):
            with self.assertRaises(Exception) as raised:
                async with store.company_transaction(self.database, self.who) as operation:
                    await operation.session.execute(store.text(f"UPDATE chat_questions SET {change}"))  # noqa: S608
            self.assertNotIsInstance(raised.exception, AssertionError)


class ContinuedTests(AnswerTestCase):
    async def test_the_next_question_continues_the_chosen_version(self):
        """A versão de antes da troca de conta não serve, e a pessoa que a escolhe recebe uma pergunta."""
        tab = await self.page(ANA)
        (events, _) = await self.talk(tab, "Tem estoque do código 0012-A?", "E agora?")
        question = events[0][1]
        self.assertIn("consulta", str(events[-1][1]["situacao"]["tipo"]))
        conversation = question["conversa"]
        path = f"/conversas/{conversation}/perguntas"
        last = (await tab.get(f"/conversas/{conversation}")).json()["perguntas"][-1]
        body = {"tentativa": 1, "outra_versao": True}
        again = await Reading(tab.code, f"{path}/{last['id']}/tentativa", body).rest()
        self.assertEqual(again[-1][1]["situacao"]["estado"], "concluida", again)
        turn = (await tab.get(f"/conversas/{conversation}")).json()["perguntas"][-1]
        self.assertEqual(turn["versoes"], [1, 2])
        spent = self.query("SELECT count(*) FROM ai_usage WHERE origin_id = %s", last["id"])
        self.assertEqual(spent, [(2,)])  # as duas somam no limite da mesma pergunta


if __name__ == "__main__":
    unittest.main()
