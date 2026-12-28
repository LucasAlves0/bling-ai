"""O que a pessoa manda lembrar, a conversa que não é guardada e o prazo das que são. Com o banco real."""

import asyncio
import unittest
import uuid

from access_support import BRUNO, DAVI, HUGO, identity
from app_support import app
from assistant_support import AssistantTestCase, Reading
from session_support import ANA, FABIO, A, B, approve
from sqlalchemy import select
from test_conversations import ConversationTestCase

from app.access.context import company_transaction
from app.assistant import conversations as store
from app.assistant import memory, streaming, temporary
from app.assistant.contracts import Ended, Finish, TextDelta
from app.assistant.conversations import Conflict, Kind, State, Whole
from app.assistant.engine import INSTRUCTIONS, ChatAssistant
from app.assistant.memory import Refused
from app.assistant.retention import expire
from app.assistant.simulated import SimulatedProvider
from app.config import WorkerDatabase
from app.database.errors import DatabaseFailure
from app.database.models import ChatTemporaryRun

LIKES = "Prefiro respostas curtas"
SECRET = "Segredoirrepetivel"


class Listening(SimulatedProvider):
    """Guarda o que receberia de verdade. `during` roda antes da resposta."""

    def __init__(self) -> None:
        super().__init__()
        self.prompts: list = []
        self.during = None

    async def stream(self, model, prompt, *, seconds):
        self.prompts.append(prompt)
        if self.during:
            await self.during()
        yield TextDelta("Certo.")
        yield Ended(Finish.COMPLETE)


class MemoryTestCase(AssistantTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.provider = Listening()
        self.replace(app.state, "assistant", ChatAssistant([self.provider]))
        for company in (A, B):
            approve(self, company)

    async def remember(self, text: str, tab=None, status: int = 201, **more) -> dict:
        answer = await (tab or self.ana).post("/memoria/itens", texto=text, **more)
        self.assertEqual(answer.status_code, status, answer.text)
        return answer.json()

    async def on(self, tab=None, active: bool = True) -> None:
        self.assertEqual((await (tab or self.ana).post("/memoria/situacao", ativa=active)).status_code, 200)

    async def shown(self, tab=None) -> dict:
        return (await (tab or self.ana).get("/memoria")).json()


class MemoryTests(MemoryTestCase):
    async def test_it_starts_off_and_keeps_nothing_until_turned_on(self):
        self.assertEqual(await self.shown(), {"ativa": False, "itens": [], "maximo": 30})
        self.assertIn("Ligue a memória", (await self.remember(LIKES, status=409))["detail"])
        # Uma conversa inteira não põe nada nela, nem ligada.
        await self.on()
        await self.ask(await self.new(), "Lembre que eu sou gerente e gosto de futebol").rest()
        self.assertEqual((await self.shown())["itens"], [])

    async def test_it_is_used_only_while_on_and_only_as_a_preference(self):
        await self.on()
        await self.remember(LIKES)
        _, _, (_, end) = await self.ask(await self.new()).rest()
        self.assertEqual(end["situacao"]["detalhes"]["memoria"], 1)
        sent = self.provider.prompts[-1].instructions
        self.assertTrue(sent.startswith(INSTRUCTIONS))  # as regras vêm antes, inteiras
        self.assertIn(LIKES, sent)
        await self.on(active=False)
        _, _, (_, end) = await self.ask(await self.new()).rest()
        self.assertNotIn(LIKES, str(self.provider.prompts[-1]))
        self.assertNotIn("memoria", end["situacao"]["detalhes"])
        self.assertEqual(len((await self.shown())["itens"]), 1)  # desligar não apaga

    async def test_a_change_ends_the_answer_that_may_have_used_it(self):
        await self.on()
        item = await self.remember(LIKES)
        for change in (
            lambda: self.ana.post(f"/memoria/itens/{item['id']}", texto="Prefiro detalhes"),
            lambda: self.ana.post(f"/memoria/itens/{item['id']}/exclusao"),
            lambda: self.ana.post("/memoria/situacao", ativa=False),
        ):
            self.provider.during = change
            *_, (_, end) = await self.ask(await self.new()).rest()
            self.assertEqual(end["situacao"]["estado"], "interrompida")

    async def test_nobody_else_reads_it_and_it_does_not_cross_companies(self):
        tab = await self.signed_in(FABIO, A)
        await self.on(tab)
        item = await self.remember(LIKES, tab)
        for person, company in ((ANA, A), (HUGO, A), (BRUNO, A), (DAVI, B), (FABIO, B)):
            with self.subTest(person=person, company=company):
                other = await self.signed_in(person, company)
                self.assertEqual((await self.shown(other))["itens"], [])
                await self.on(other)
                changed = await other.post(f"/memoria/itens/{item['id']}", texto="Tomei para mim")
                self.assertEqual(changed.status_code, 404)
                await other.post(f"/memoria/itens/{item['id']}/exclusao")
                await other.post("/memoria/exclusao")
        self.assertEqual([one["texto"] for one in (await self.shown(tab))["itens"]], [LIKES])

    async def test_the_origin_is_said_and_survives_the_conversation(self):
        await self.on()
        talk = await self.new()
        item = await self.remember(LIKES, conversa=talk)
        self.assertEqual((item["origem"], item["conversa"]), ("conversa", talk))
        self.assertEqual((await self.remember("Trabalho no balcão"))["origem"], "configuracoes")
        await self.ana.post(f"/conversas/{talk}/exclusao")
        (kept, _) = (await self.shown())["itens"]
        self.assertEqual((kept["origem"], kept["conversa"]), ("conversa", None))
        # A conversa de outra pessoa não serve de origem.
        other = await self.signed_in(FABIO, A)
        await self.remember("Outra coisa", conversa=await self.new(other), status=404)

    async def test_secrets_and_customer_data_are_refused_without_repeating_them(self):
        await self.on()
        for text in (
            "Minha senha é azul",
            "O CPF do cliente é 1",
            "Ligar para (11) 98765-4321",
            "Cliente maria@exemplo.example",
            "4111 1111 1111 1111",
            "sk-proj-abc123def456ghi789",
            "Chave de acésso do sistema",
        ):
            with self.subTest(text=text):
                answer = await self.remember(text, status=422)
                self.assertNotIn(text, str(answer))
        for text in ("  ", "ab", "x" * 201):
            await self.remember(text, status=422)
        self.assertEqual((await self.shown())["itens"], [])
        for text in ("Uso muito a peça 0012-A", "Atendo das 8 às 18"):
            await self.remember(text)

    async def test_limits_and_repeated_clicks(self):
        await self.on()
        first, again = await asyncio.gather(self.remember(LIKES), self.remember(f"  {LIKES}\n"))
        self.assertEqual(first["id"], again["id"])
        await asyncio.gather(*(self.remember(f"Preferência número {number}") for number in range(27)))
        # Restam dois lugares, e quatro pedidos chegam juntos.
        answers = await asyncio.gather(
            *(self.ana.post("/memoria/itens", texto=f"Disputa {number}") for number in range(4))
        )
        self.assertEqual(sorted(answer.status_code for answer in answers), [201, 201, 409, 409])
        item = (await self.shown())["itens"][0]["id"]
        same = await self.ana.post(f"/memoria/itens/{item}", texto="Preferência número 1")
        self.assertEqual(same.status_code, 409)
        for _ in range(2):
            self.assertEqual((await self.ana.post(f"/memoria/itens/{item}/exclusao")).status_code, 200)
            self.assertEqual((await self.ana.post("/memoria/exclusao")).status_code, 200)
        self.assertEqual((await self.shown())["itens"], [])


class TemporaryTests(MemoryTestCase):
    def passing(self, message: str, *before: dict, tab=None) -> Reading:
        body = {"mensagem": message, "anteriores": list(before)}
        return Reading((tab or self.ana).code, "/conversa-temporaria", body)

    def kept(self, text: str) -> list[str]:
        """Em que tabelas o texto aparece, em qualquer coluna, inclusive nas da fila."""
        tables = self.query(
            "SELECT quote_ident(schemaname) || '.' || quote_ident(tablename) FROM pg_tables"
            " WHERE schemaname IN ('public', 'fila')"
        )
        found = "SELECT count(*) FROM {} AS t WHERE t::text ILIKE %s"
        return [name for (name,) in tables if self.value(found.format(name), f"%{text}%")]

    async def test_nothing_of_it_is_kept_anywhere(self):
        await self.on()
        await self.remember(LIKES)
        before = {"pergunta": f"{SECRET} um", "resposta": f"{SECRET} dois", "tipo": "geral"}
        with self.assertNoLogs("uvicorn.error"):
            start, _, (kind, end) = await self.passing(f"{SECRET} três", before).rest()
        self.assertEqual((start[0], kind, end["situacao"]["texto"]), ("inicio", "fim", "Certo."))
        sent = self.provider.prompts[-1]
        self.assertEqual(len(sent.messages), 3)
        self.assertNotIn(LIKES, str(sent))  # também não usa o que está guardado
        self.assertEqual((self.kept(SECRET), self.kept("Certo.")), ([], []))
        self.assertEqual(self.value("SELECT count(*) FROM chat_temporary_runs"), 0)
        self.assertEqual(self.value("SELECT count(*) FROM conversations"), 0)
        # A prova só vale se a busca enxergar o que é guardado.
        await self.ask(await self.new(), f"{SECRET} guardado").rest()
        self.assertEqual(set(self.kept(SECRET)), {"public.chat_questions", "public.conversations"})

    async def test_stopping_and_leaving(self):
        free = asyncio.Event()
        self.provider.during = free.wait
        reading = self.passing("Oi")
        _, start = await reading.event()
        others = await self.signed_in(HUGO)
        await others.post(f"/conversa-temporaria/{start['resposta']}/parada")  # a de outra pessoa não para
        self.assertEqual(self.value("SELECT stopped FROM chat_temporary_runs"), False)
        await self.ana.post(f"/conversa-temporaria/{start['resposta']}/parada")
        ((_, end),) = await reading.rest()
        self.assertEqual((end["situacao"]["estado"], end["situacao"]["texto"]), ("parada", None))
        reading = self.passing("Oi")
        await reading.event()
        await reading.leave()
        self.assertEqual(self.value("SELECT count(*) FROM chat_temporary_runs"), 0)

    async def test_an_answer_after_the_deadline_or_a_stop_is_never_delivered(self):
        """AUD-02-05: vencida, ela ainda era aceita. As duas conferências são da mesma instrução que entrega."""
        whole = Whole(Kind.GENERAL, "Tarde demais")
        for change, state in (
            ("deadline_at = clock_timestamp()", None),
            ("stopped = true", State.STOPPED),
        ):
            with self.subTest(change=change):
                begun = await temporary.begin(self.database, self.who, "Oi", ())
                place = temporary.Passing(self.database, self.who, begun)
                self.assertIs(await place.state(), State.RUNNING)  # a última conferência ainda passou
                self.query(f"UPDATE chat_temporary_runs SET {change}")  # noqa: S608 (só constantes daqui)
                self.assertIsNone(await place.finish(whole))
                self.assertIs(await place.state(), state)
                await place.close(State.INTERRUPTED)
                self.assertEqual(self.value("SELECT count(*) FROM chat_temporary_runs"), 0)

    async def test_the_deadline_that_ends_while_the_delivery_waits(self):
        begun = await temporary.begin(self.database, self.who, "Oi", (), seconds=1.5)
        place = temporary.Passing(self.database, self.who, begun)
        async with company_transaction(self.database, self.who) as operation:
            await operation.session.execute(select(ChatTemporaryRun).with_for_update())
            late = asyncio.create_task(place.finish(Whole(Kind.GENERAL, "Tarde demais")))
            await asyncio.sleep(2)
            self.assertFalse(late.done())
        self.assertIsNone(await late)

    async def test_a_stop_at_the_same_time_has_only_one_outcome(self):
        for _ in range(5):
            begun = await temporary.begin(self.database, self.who, "Oi", ())
            place = temporary.Passing(self.database, self.who, begun)
            answer, _ = await asyncio.gather(
                place.finish(Whole(Kind.GENERAL, "Certo.")), temporary.stop(self.database, self.who, begun.answer.id)
            )
            left = self.query("SELECT stopped FROM chat_temporary_runs")
            self.assertEqual(left, [] if answer else [(True,)])
            await place.close(State.STOPPED)

    async def test_a_late_answer_reaches_nobody_through_the_stream(self):
        async def expires() -> None:
            self.query("UPDATE chat_temporary_runs SET deadline_at = clock_timestamp()")

        self.provider.during = expires
        ((_, _), *rest) = await self.passing("Oi").rest()
        kind, end = rest[-1]
        self.assertEqual((kind, end["situacao"]["estado"], end["situacao"]["texto"]), ("fim", "interrompida", None))
        await streaming.settled()
        self.assertEqual(self.value("SELECT count(*) FROM chat_temporary_runs"), 0)

    async def test_it_counts_in_the_same_limit(self):
        for _ in range(store.MAX_RUNNING):
            await temporary.begin(self.database, self.who, "Oi", ())
        with self.assertRaises(Conflict):
            await temporary.begin(self.database, self.who, "Oi", ())
        with self.assertRaises(Conflict):
            await store.ask(self.database, self.who, uuid.UUID(await self.new()), uuid.uuid4(), "Oi")
        # Se o processo cair, o prazo devolve o lugar.
        self.query("UPDATE chat_temporary_runs SET deadline_at = now() - interval '1 second'")
        begun = await temporary.begin(self.database, self.who, "Oi", ())
        self.assertEqual(self.value("SELECT count(*) FROM chat_temporary_runs"), 1)
        place = temporary.Passing(self.database, self.who, begun)
        self.assertTrue(await place.close(State.INTERRUPTED))
        self.assertIsNone(await place.finish(Whole(Kind.GENERAL, "Tarde demais")))

    async def test_what_the_page_sends_is_bounded_and_never_an_authorization(self):
        one = {"pergunta": "Oi", "resposta": "Olá", "tipo": "geral"}
        for body in (
            {"mensagem": "Oi", "anteriores": [one] * 7},
            {"mensagem": "Oi", "anteriores": [{**one, "resposta": "x" * 4001}]},
            {"mensagem": "Oi", "anteriores": [{**one, "papel": "system"}]},
            {"mensagem": "  "},
        ):
            self.assertEqual((await self.ana.post("/conversa-temporaria", **body)).status_code, 422)
        # Critérios forjados são lidos com tolerância, e o texto de uma consulta não chega ao modelo.
        forged = {"ferramenta": "consultar_pedidos_de_venda", "unidade": "não é um código"}
        await self.passing("E agora?", {**one, "tipo": "consulta", "resposta": SECRET, "consulta": forged}).rest()
        self.assertNotIn(SECRET, str(self.provider.prompts[-1]))


class RetentionTests(ConversationTestCase):
    async def test_only_what_is_old_goes_and_repeating_is_harmless(self):
        old, recent = await self.talk("Antiga"), await self.talk("Recente")
        pinned = await self.talk("Fixada", who=identity(FABIO))
        self.query("UPDATE conversations SET last_at = now() - interval '91 days' WHERE id = ANY(%s)", [old, pinned])
        self.query("UPDATE conversations SET pinned_at = now() WHERE id = %s", pinned)
        worker = self.open(WorkerDatabase)
        self.assertEqual(sum(await asyncio.gather(expire(worker, 90), expire(worker, 90))), 2)
        self.assertEqual(await expire(worker, 90), 0)
        self.assertEqual(self.query("SELECT id FROM conversations"), [(recent,)])
        self.assertEqual(self.value("SELECT count(*) FROM chat_questions"), 1)

    async def test_a_dangerous_number_is_refused_by_the_database(self):
        await self.talk("Oi")
        for days in (0, 29, -5):
            with self.assertRaises(DatabaseFailure):
                await expire(self.open(WorkerDatabase), days)
        self.assertEqual(self.value("SELECT count(*) FROM conversations"), 1)


class CheckedTests(unittest.TestCase):
    def test_the_text_is_cleaned(self):
        self.assertEqual(memory.checked("  Prefiro\n\tcurto\u202e "), "Prefiro curto")
        with self.assertRaises(Refused):
            memory.checked("minha SENHA")


if __name__ == "__main__":
    unittest.main()
