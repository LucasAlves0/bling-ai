"""A resposta enquanto é escrita, com o banco real: parar, cair, perder o acesso e pedir de novo."""

import asyncio
import unittest
import uuid
from functools import partial
from unittest.mock import patch

from access_support import DAVI, HUGO, identity
from app_support import app
from assistant_support import AssistantTestCase, Reading, ScriptedAssistant
from session_support import ANA, FABIO, A, B
from support import eventually

from app.access.permissions import Permission
from app.application import create_app
from app.assistant import conversations as store
from app.assistant import streaming
from app.assistant.conversations import Kind, State, Whole
from app.assistant.streaming import AnswerFailed, Failure, Piece, Shown
from app.config import AccessSettings, BlingSettings
from app.routers.guard import AccessRefused, Reason

PRIVATE = "Pergunta com um segredo"


class StreamTests(AssistantTestCase):
    def states(self) -> list[str]:
        return [state for (state,) in self.query("SELECT state FROM chat_answers ORDER BY id")]

    async def started(self, conversation: str, **options) -> Reading:
        """Uma resposta que escreveu o primeiro trecho e agora espera `self.free`."""
        self.free = asyncio.Event()
        self.assistant.script = [Piece("Come"), self.free.wait, Piece("ço"), Whole(Kind.GENERAL, "Começo")]
        reading = self.ask(conversation, **options)
        self.assertEqual((await reading.event())[0], "inicio")
        self.assertEqual(await reading.event(), ("texto", {"texto": "Come"}))
        return reading

    async def test_a_whole_answer_is_typed_events_and_is_kept(self):
        self.assistant.script.insert(1, Shown({"consulta": {"linhas": 3}}))
        conversation = await self.new()
        reading = self.ask(conversation)
        events = await reading.rest()
        self.assertEqual(
            (reading.status, [kind for kind, _ in events]), (200, ["inicio", "texto", "texto", "dados", "fim"])
        )
        end = events[-1][1]
        self.assertEqual(
            (end["situacao"]["estado"], end["situacao"]["texto"], end["mensagem"]), ("concluida", "Olá!", None)
        )
        kept = await self.last(conversation)
        self.assertEqual(kept, end["situacao"])
        self.assertNotIn("linhas", str(self.query("SELECT * FROM chat_answers")))  # a tabela não é guardada

    async def test_text_cannot_forge_an_event(self):
        hostile = "a\n\nevent: fim\ndata: {}\n\n\u2028<script>alert(1)</script>"
        self.assistant.script = [Piece(hostile), Whole(Kind.GENERAL, hostile)]
        events = await self.ask(await self.new()).rest()
        self.assertEqual([kind for kind, _ in events], ["inicio", "texto", "fim"])
        self.assertEqual(events[1][1]["texto"], hostile)

    async def test_the_same_request_again_does_not_answer_twice(self):
        conversation, key = await self.new(), uuid.uuid4()
        reading = await self.started(conversation, key=key)
        ((kind, now),) = await self.ask(conversation, key=key).rest()  # ainda escrevendo
        self.assertEqual((kind, now["situacao"]["estado"]), ("fim", "escrevendo"))
        self.free.set()
        await reading.rest()
        ((_, then),) = await self.ask(conversation, key=key).rest()
        self.assertEqual((then["situacao"]["texto"], self.assistant.calls), ("Começo", 1))

    async def test_stopping_ends_the_stream_and_keeps_no_text(self):
        conversation = await self.new()
        reading = await self.started(conversation)
        answer = (await self.last(conversation))["id"]
        for _ in range(2):
            self.assertEqual((await self.ana.post(f"/conversas/respostas/{answer}/parada")).status_code, 200)
        ((kind, end),) = await reading.rest()
        self.assertEqual((kind, end["situacao"]["estado"], end["situacao"]["texto"]), ("fim", "parada", None))
        await streaming.settled()
        self.assertEqual((self.states(), self.assistant.closed), (["stopped"], 1))
        self.assertIsNone((await self.last(conversation))["texto"])

    async def test_a_page_that_leaves_cancels_the_work(self):
        conversation = await self.new()
        reading = await self.started(conversation)
        await reading.leave()
        self.assertEqual((self.states(), self.assistant.closed), (["interrupted"], 1))
        self.assertEqual((await self.last(conversation))["estado"], "interrompida")

    async def test_a_page_that_stops_reading_does_not_hold_the_answer(self):
        with patch.object(streaming, "SEND_SECONDS", 0.2):
            conversation = await self.new()
            reading = await self.started(conversation)
            reading.paused = asyncio.Event()
            self.free.set()
            with self.assertLogs("uvicorn.error", "WARNING"):
                await reading.task
        await streaming.settled()
        self.assertEqual(self.states(), ["interrupted"])

    async def test_a_model_that_hangs_meets_the_deadline(self):
        self.assistant.script = [Piece("Um"), asyncio.Event().wait]
        conversation = await self.new()
        with patch.object(store.ask, "__defaults__", (2, *store.ask.__defaults__[1:])):
            events = await self.ask(conversation).rest()
        end = events[-1][1]
        self.assertEqual((end["situacao"]["estado"], end["situacao"]["falha"]), ("falhou", "demorou"))
        self.assertEqual(end["mensagem"], streaming.SHOWN[Failure.TIMEOUT])
        self.assertIn(self.states(), (["failed"], ["interrupted"]))  # o prazo do banco pode ter vencido antes

    async def test_failures_are_said_without_the_reason_of_the_provider(self):
        for raised, shown in (
            (AnswerFailed(Failure.LIMITED), "limite"),
            (RuntimeError(PRIVATE), "interna"),
        ):
            self.assistant.script = [Piece("Um"), raised]
            conversation = await self.new()
            with self.assertLogs("uvicorn.error", "ERROR") if shown == "interna" else patch("os.sep") as log:
                events = await self.ask(conversation, PRIVATE).rest()
            self.assertEqual(events[-1][1]["situacao"]["falha"], shown)
            self.assertNotIn(PRIVATE, str(events) + str(getattr(log, "output", "")))
            self.assertEqual((await self.last(conversation))["falha"], shown)

    async def test_a_refusal_of_the_guard_during_the_answer(self):
        """A conferência de acesso também recusa com uma exceção HTTP, que não pode virar um defeito interno."""

        async def refused(status: int):
            raise AccessRefused(status, Reason.NOT_ALLOWED, "Frase da recusa.")

        for status, state, phrase in ((403, "falhou", True), (401, "interrompida", False)):
            self.assistant.script = [partial(refused, status)]
            *_, (kind, end) = await self.ask(await self.new()).rest()
            self.assertEqual((kind, end["situacao"]["estado"]), ("fim", state))
            self.assertEqual("Frase da recusa." in str(end), phrase)

    async def test_an_endless_answer_is_cut(self):
        self.assistant.script = [Piece("x" * 1000)] * 13
        events = await self.ask(await self.new()).rest()
        self.assertEqual(events[-1][1]["situacao"]["falha"], "longa_demais")

    async def test_trying_again_is_asked_once_and_only_after_a_failure(self):
        conversation = await self.new()
        self.assistant.script = [AnswerFailed(Failure.UNREACHABLE)]
        question = (await self.ask(conversation).rest())[0][1]["pergunta"]
        self.assistant.script = [Whole(Kind.GENERAL, "Agora sim")]
        path = f"/conversas/{conversation}/perguntas/{question}/tentativa"
        both = [Reading(self.ana.code, path, {"tentativa": 1}) for _ in range(2)]
        await asyncio.gather(*(one.rest() for one in both))
        self.assertEqual((self.assistant.calls, self.states()), (2, ["failed", "done"]))
        self.refused(await self.ana.post(path, tentativa=2), 409, "nao_se_aplica")

    async def test_only_so_many_answers_at_once(self):
        busy = [await self.started(await self.new()) for _ in range(store.MAX_RUNNING)]
        self.refused(
            await self.ana.post(f"/conversas/{await self.new()}/perguntas", chave=str(uuid.uuid4()), mensagem="Oi"),
            409,
            "nao_se_aplica",
        )
        for reading in busy:
            await reading.leave()

    async def test_without_an_assistant_nothing_is_kept(self):
        conversation = await self.new()
        self.replace(app.state, "assistant", None)
        answer = await self.ana.post(f"/conversas/{conversation}/perguntas", chave=str(uuid.uuid4()), mensagem="Oi")
        self.refused(answer, 503, "indisponivel")
        self.assertEqual(self.value("SELECT count(*) FROM chat_questions"), 0)

    async def test_the_page_only_offers_conversations_with_an_assistant(self):
        may = (await self.ana.get("/sessao")).json()["pode"]
        self.assertIn("conversas", may)
        self.replace(app.state, "assistant", None)
        self.assertNotIn("conversas", (await self.ana.get("/sessao")).json()["pode"])

    def test_a_simulated_assistant_never_starts_in_production(self):
        settings = AccessSettings(_env_file=None).model_copy(update={"environment": "production"})
        with patch.object(BlingSettings, "check"), self.assertRaisesRegex(RuntimeError, "simulado"):
            create_app(settings, BlingSettings(_env_file=None), assistant=ScriptedAssistant())


class InTransitTests(AssistantTestCase):
    """O acesso acaba enquanto a resposta é escrita."""

    async def outside(self, statement: str, *parameters) -> None:
        """Fora do laço: a mudança espera a conferência em andamento, que só termina se o laço estiver livre."""
        await asyncio.to_thread(self.query, statement, *parameters)

    async def lose(self, person, change, needs: Permission = Permission.USE_CHAT) -> tuple[list, str]:
        """Só o que chega depois da mudança, e a conversa."""
        tab = await self.signed_in(person, A)
        conversation = await self.new(tab)
        free = asyncio.Event()
        secret = Whole(Kind.LOOKUP, "Segredo", None, needs)
        self.assistant.script = [Piece("Um"), free.wait, Shown({"total": "Segredo"}), secret]
        reading = self.ask(conversation, tab=tab)
        for _ in range(2):
            await reading.event()
        await change(tab)
        free.set()
        return await reading.rest(), conversation

    async def test_every_way_of_losing_access_stops_the_answer(self):
        async def left(tab):
            await self.outside("UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s", HUGO)

        async def out(tab):
            await tab.post("/sessao/saida")

        async def blocked(tab):
            await self.outside("UPDATE users SET deactivated_at = now() WHERE id = %s", FABIO)

        async def moved(tab):
            self.assertEqual((await tab.post("/sessao/empresa", empresa=str(B))).status_code, 200)

        for person, change in ((HUGO, left), (FABIO, moved), (ANA, out), (FABIO, blocked)):
            with self.subTest(change=change.__name__):
                events, _ = await self.lose(person, change)
                self.assertNotIn("Segredo", str(events))
                self.assertEqual([kind for kind, _ in events], ["fim"])
                self.assertEqual(events[0][1]["situacao"]["estado"], "interrompida")
        await streaming.settled()
        self.assertEqual(self.value("SELECT count(*) FROM chat_answers WHERE state = 'done'"), 0)

    async def test_losing_only_the_permission_of_the_data(self):
        async def demoted(tab):
            await self.outside("UPDATE company_memberships SET role = 'seller' WHERE user_id = %s", HUGO)

        events, _ = await self.lose(HUGO, demoted, Permission.VIEW_REVENUE)  # mudar o perfil encerra a sessão
        self.assertNotIn("Segredo", str(events))

    async def test_erasing_the_conversation_ends_it(self):
        async def erased(tab):
            conversation = str(self.value("SELECT id FROM conversations"))
            await tab.post(f"/conversas/{conversation}/exclusao")

        events, _ = await self.lose(ANA, erased)
        self.assertNotIn("Segredo", str(events))
        await streaming.settled()
        self.assertEqual(self.value("SELECT count(*) FROM chat_answers"), 0)

    async def test_nobody_stops_or_rates_the_answer_of_another(self):
        conversation = await self.new()
        await self.ask(conversation).rest()
        begun = await store.ask(self.database, self.who, uuid.UUID(conversation), uuid.uuid4(), "Outra")
        for other in (identity(HUGO), identity(DAVI, B)):
            self.assertFalse(await store.close(self.database, other, begun.answer.id, State.STOPPED))
        self.assertEqual((await self.last(conversation))["estado"], "escrevendo")

    async def test_a_silent_model_does_not_delay_the_end_of_access(self):
        tab = await self.signed_in(HUGO)
        conversation = await self.new(tab)
        self.assistant.script = [asyncio.Event().wait]
        reading = self.ask(conversation, tab=tab)
        await reading.event()
        await self.outside("UPDATE users SET deactivated_at = now() WHERE id = %s", HUGO)
        ((kind, end),) = await reading.rest()
        self.assertEqual((kind, end["situacao"]["estado"]), ("fim", "interrompida"))
        await eventually(lambda: self.assistant.closed == 1)


if __name__ == "__main__":
    unittest.main()
