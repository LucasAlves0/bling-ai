"""Conversas privadas com o banco real: de quem são, em que ordem aparecem e o que some ao apagar."""

import asyncio
import unittest
import uuid
from unittest.mock import patch

from access_support import BRUNO, DAVI, HUGO, identity
from session_support import ANA, FABIO, A, B
from sqlalchemy import text
from test_session_routes import Browser, SessionRouteTestCase

from app.access.permissions import AccessDenied, Permission
from app.assistant import conversations as store
from app.assistant.conversations import Conflict, Kind, NotFound, State, Whole
from app.config import WorkerDatabase
from app.database.errors import DatabaseFailure

TABLES = "conversations", "chat_questions", "chat_answers"
HELLO = Whole(Kind.GENERAL, "Olá!")


class ConversationTestCase(SessionRouteTestCase):
    async def talk(self, *questions: str, who=None, whole: Whole = HELLO) -> uuid.UUID:
        """Uma conversa com estas perguntas, todas respondidas."""
        who = who or identity(ANA)
        conversation = await store.create(self.database, who, uuid.uuid4())
        for question in questions:
            begun = await store.ask(self.database, who, conversation, uuid.uuid4(), question)
            await store.finish(self.database, who, begun.answer.id, whole)
        return conversation

    async def titles(self, tab: Browser, query: str = "") -> list[str]:
        view = (await tab.get(f"/conversas{query}")).json()
        return [one["titulo"] for one in view["fixadas"] + view["recentes"]]


class PrivacyTests(ConversationTestCase):
    async def test_nobody_else_reaches_a_conversation_in_any_way(self):
        """Nem o proprietário, nem o administrador, nem a mesma pessoa em outra empresa."""
        mine = await self.talk("Qual peça serve?", who=identity(FABIO))
        question, answer = self.query("SELECT question_id, id FROM chat_answers")[0]
        others = (identity(ANA), identity(HUGO), identity(BRUNO), identity(DAVI, B), identity(FABIO, B))
        for other in others:
            with self.subTest(other=other):
                self.assertEqual((await store.listing(self.database, other)).recent, ())
                for attempt in (
                    store.opened(self.database, other, mine),
                    store.change(self.database, other, mine, title="Minha"),
                    store.ask(self.database, other, mine, uuid.uuid4(), "E agora?"),
                    store.retry(self.database, other, mine, question, 1),
                    store.rate(self.database, other, answer, 1),
                ):
                    with self.assertRaises(NotFound):
                        await attempt
                self.assertIsNone(await store.still_running(self.database, other, answer))
                await store.erase(self.database, other, mine)
        self.assertEqual(self.query("SELECT title FROM conversations"), [("Qual peça serve?",)])

    async def test_the_database_alone_hides_and_refuses(self):
        await self.talk("Qual peça serve?", who=identity(FABIO))
        for user, company in ((ANA, A), (FABIO, B), (None, A), (FABIO, None)):
            async with self.raw(user, company) as session:
                for table in TABLES:
                    count = await session.scalar(text(f"SELECT count(*) FROM {table}"))  # noqa: S608
                    self.assertEqual(count, 0, (user, company, table))
        with self.assertRaises(DatabaseFailure):  # em nome de outra pessoa
            async with self.raw(ANA, A) as session:
                await session.execute(
                    text("INSERT INTO conversations (company_id, user_id, request_key) VALUES (:a, :p, uuidv7())"),
                    {"a": A, "p": FABIO},
                )
        with self.assertRaises(DatabaseFailure):  # o worker não lê conversas
            async with self.open(WorkerDatabase).transaction() as session:
                await session.execute(text("SELECT FROM conversations"))

    async def test_a_known_id_answers_the_same_as_an_unknown_one(self):
        mine = await self.talk("Segredo", who=identity(FABIO))
        tab = await self.signed_in(ANA)
        for method, path, body in (("GET", "", None), ("POST", "", {"titulo": "x"})):
            answers = [await tab.send(method, f"/conversas/{one}{path}", body) for one in (mine, uuid.uuid4())]
            self.assertEqual(*[self.refused(answer, 404, "nao_se_aplica") for answer in answers])

    async def test_changing_company_changes_the_list(self):
        await self.talk("Na Aurora", who=identity(FABIO))
        await self.talk("Na Reparo", who=identity(FABIO, B))
        tab = await self.signed_in(FABIO, A)
        self.assertEqual(await self.titles(tab), ["Na Aurora"])
        await tab.post("/sessao/empresa", empresa=str(B))
        self.assertEqual(await self.titles(tab), ["Na Reparo"])

    async def test_who_left_the_company_reads_nothing(self):
        mine = await self.talk("Oi", who=identity(FABIO))
        self.query("UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s", FABIO)
        with self.assertRaises(AccessDenied):
            await store.opened(self.database, identity(FABIO), mine)

    async def test_the_same_key_in_two_accounts_is_two_conversations(self):
        key = uuid.uuid4()
        made = {await store.create(self.database, who, key) for who in (identity(FABIO), identity(FABIO, B))}
        again = await asyncio.gather(*(store.create(self.database, identity(FABIO), key) for _ in range(6)))
        self.assertEqual((len(made), len(set(again)), set(again) <= made), (2, 1, True))


class KeptAnswersTests(ConversationTestCase):
    async def test_reading_again_asks_for_the_same_permission(self):
        """O total que a pessoa viu como administradora não continua com ela como vendedora."""
        total = Whole(Kind.LOOKUP, "Foram 3 pedidos, R$ 90,00.", {"consulta": "total"}, Permission.VIEW_REVENUE)
        mine = await self.talk("Quanto vendemos?", who=identity(HUGO), whole=total)
        kept = (await store.opened(self.database, identity(HUGO), mine)).turns[0].answer
        self.assertEqual((kept.body, kept.withheld), (total.body, False))
        self.query("UPDATE company_memberships SET role = 'seller' WHERE user_id = %s", HUGO)
        now = (await store.opened(self.database, identity(HUGO), mine)).turns[0].answer
        self.assertEqual((now.state, now.body, now.detail, now.withheld), (State.DONE, None, None, True))
        # Procurar pelo valor não o confirma.
        self.assertEqual((await store.listing(self.database, identity(HUGO), search="90,00")).recent, ())

    async def test_stock_of_a_unit_the_person_left_is_withheld(self):
        unit = self.value("SELECT unit_id FROM unit_memberships WHERE user_id = %s AND company_id = %s", FABIO, A)
        stock = Whole(Kind.LOOKUP, "Há 4.", None, Permission.VIEW_STOCK, frozenset({unit}))
        mine = await self.talk("Tem no estoque?", who=identity(FABIO), whole=stock)
        self.assertEqual((await store.opened(self.database, identity(FABIO), mine)).turns[0].answer.body, "Há 4.")
        self.query(
            "UPDATE unit_memberships SET deactivated_at = now() WHERE user_id = %s AND company_id = %s", FABIO, A
        )
        self.assertTrue((await store.opened(self.database, identity(FABIO), mine)).turns[0].answer.withheld)

    async def test_a_finished_answer_never_changes(self):
        await self.talk("Oi")
        with self.assertRaises(DatabaseFailure):
            async with self.raw(ANA, A) as session:
                await session.execute(text("UPDATE chat_answers SET body = 'Outra coisa'"))
        answer = self.value("SELECT id FROM chat_answers")
        for rating in (1, -1, None):
            await store.rate(self.database, identity(ANA), answer, rating)
            self.assertEqual(self.value("SELECT rating FROM chat_answers"), rating)

    async def test_two_questions_at_once_are_one_answer_at_a_time(self):
        who = identity(ANA)
        conversation = await store.create(self.database, who, uuid.uuid4())
        asked = await asyncio.gather(
            *(store.ask(self.database, who, conversation, uuid.uuid4(), f"Pergunta {n}") for n in range(5)),
            return_exceptions=True,
        )
        self.assertEqual(sum(not isinstance(one, Exception) for one in asked), 1)
        self.assertEqual({type(one) for one in asked if isinstance(one, Exception)}, {Conflict})
        self.assertEqual(self.value("SELECT count(*) FROM chat_questions"), 1)

    async def test_many_tabs_together_do_not_pass_the_limit(self):
        who = identity(ANA)
        talks = [await store.create(self.database, who, uuid.uuid4()) for _ in range(6)]
        asked = await asyncio.gather(
            *(store.ask(self.database, who, one, uuid.uuid4(), "Oi") for one in talks), return_exceptions=True
        )
        self.assertEqual(sum(not isinstance(one, Exception) for one in asked), store.MAX_RUNNING)
        self.assertEqual({type(one) for one in asked if isinstance(one, Exception)}, {Conflict})
        # O limite é da pessoa, e não da empresa.
        other = await store.create(self.database, identity(FABIO), uuid.uuid4())
        self.assertTrue((await store.ask(self.database, identity(FABIO), other, uuid.uuid4(), "Oi")).mine)

    async def test_the_same_request_is_one_question(self):
        who, key = identity(ANA), uuid.uuid4()
        conversation = await store.create(self.database, who, uuid.uuid4())
        asked = await asyncio.gather(*(store.ask(self.database, who, conversation, key, "Oi") for _ in range(5)))
        self.assertEqual(([one.mine for one in asked].count(True), len({one.answer.id for one in asked})), (1, 1))
        with self.assertRaises(Conflict):
            await store.ask(self.database, who, conversation, key, "Outra")

    async def test_erasing_while_the_answer_is_written_leaves_nothing(self):
        who = identity(ANA)
        conversation = await store.create(self.database, who, uuid.uuid4())
        begun = await store.ask(self.database, who, conversation, uuid.uuid4(), "Oi")
        await asyncio.gather(
            store.erase(self.database, who, conversation), store.erase(self.database, who, conversation)
        )
        self.assertIsNone(await store.finish(self.database, who, begun.answer.id, HELLO))
        self.assertEqual([self.value(f"SELECT count(*) FROM {table}") for table in TABLES], [0, 0, 0])  # noqa: S608

    async def test_a_process_that_died_does_not_hold_the_conversation(self):
        who = identity(ANA)
        conversation = await store.create(self.database, who, uuid.uuid4())
        lost = await store.ask(self.database, who, conversation, uuid.uuid4(), "Oi", seconds=0)
        (turn,) = (await store.opened(self.database, who, conversation)).turns
        self.assertEqual(turn.answer.state, State.INTERRUPTED)
        self.assertIsNone(await store.finish(self.database, who, lost.answer.id, HELLO))  # chegou depois do prazo
        again = await asyncio.gather(
            *(store.retry(self.database, who, conversation, lost.question, 1) for _ in range(4))
        )
        self.assertEqual(([one.mine for one in again].count(True), {one.answer.attempt for one in again}), (1, {2}))
        self.assertEqual(
            self.query("SELECT state FROM chat_answers ORDER BY attempt"), [("interrupted",), ("running",)]
        )

    async def test_a_stop_and_the_end_at_the_same_time_keep_only_one(self):
        who = identity(ANA)
        for _ in range(4):
            conversation = await store.create(self.database, who, uuid.uuid4())
            begun = await store.ask(self.database, who, conversation, uuid.uuid4(), "Oi")
            stopped, kept = await asyncio.gather(
                store.close(self.database, who, begun.answer.id, State.STOPPED),
                store.finish(self.database, who, begun.answer.id, HELLO),
            )
            state = self.value("SELECT state FROM chat_answers WHERE id = %s", begun.answer.id)
            self.assertEqual((stopped, kept is None), (state == "stopped", state == "stopped"))


class ListingTests(ConversationTestCase):
    async def test_pages_do_not_repeat_nor_skip(self):
        for number in range(5):
            await self.talk(f"Pergunta {number}")
        self.query("UPDATE conversations SET last_at = date_trunc('day', now())")  # todas empatadas
        tab = await self.signed_in(ANA)
        with patch.object(store, "PAGE", 2):
            seen, cursor = [], ""
            while True:
                view = (await tab.get(f"/conversas?cursor={cursor}" if cursor else "/conversas")).json()
                seen += [one["id"] for one in view["recentes"]]
                if not (cursor := view["proximo"]):
                    break
        self.assertEqual((len(seen), len(set(seen))), (5, 5))

    async def test_a_strange_cursor_is_refused(self):
        tab = await self.signed_in(ANA)
        for cursor in ("x", "????", "MjAyNi0xMi0yNXx4", "MjAyNi0xMi0yNVQwMDowMDowMHww"):
            self.refused(await tab.get(f"/conversas?cursor={cursor}"), 422, "corrigir")

    async def test_search_ignores_accents_and_takes_everything_as_text(self):
        await self.talk("Motor da Máquina de lavar", "E a correia?")
        await self.talk("100% algodão_cru \\ <b>oi</b>")
        tab = await self.signed_in(ANA)
        for term, found in (
            ("maquina", 1),
            ("MÁQUINA DE", 1),
            ("correia", 1),  # está na segunda pergunta
            ("%25", 1),
            ("_", 1),
            ("%5C", 1),
            ("%3Cb%3E", 1),
            ("%27%20OR%201%3D1", 0),
            ("", 2),
        ):
            with self.subTest(term=term):
                self.assertEqual(len(await self.titles(tab, f"?busca={term}")), found)

    async def test_renaming_pinning_and_archiving(self):
        first, second = await self.talk("Primeira"), await self.talk("Segunda")
        tab = await self.signed_in(ANA)
        self.assertEqual(await self.titles(tab), ["Segunda", "Primeira"])
        self.assertTrue((await tab.post(f"/conversas/{first}", fixada=True)).json()["fixada"])
        self.assertEqual(await self.titles(tab), ["Primeira", "Segunda"])
        changed = (await tab.post(f"/conversas/{first}", arquivada=True, titulo="  Guardada  ")).json()
        self.assertEqual((changed["fixada"], changed["arquivada"], changed["titulo"]), (False, True, "Guardada"))
        self.assertEqual(await self.titles(tab), ["Segunda"])
        self.assertEqual(await self.titles(tab, "?arquivadas=true"), ["Guardada"])
        for title in ("", "   ", "x" * 81, "a\x00b"):
            self.assertEqual((await tab.post(f"/conversas/{second}", titulo=title)).status_code, 422)
        self.assertEqual((await tab.post(f"/conversas/{second}/exclusao")).json(), {"resultado": "feito"})
        self.assertEqual((await tab.post(f"/conversas/{second}/exclusao")).json(), {"resultado": "feito"})
        self.assertEqual(await self.titles(tab), [])

    async def test_a_long_conversation_opens_from_the_end(self):
        who = identity(ANA)
        conversation = await self.talk(*(f"Pergunta {number}" for number in range(1, 6)))
        with patch.object(store, "MESSAGES", 2):
            pages, before = [], None
            while True:
                found = await store.opened(self.database, who, conversation, before)
                pages.append([turn.number for turn in found.turns])
                if (before := found.before) is None:
                    break
        self.assertEqual(pages, [[4, 5], [2, 3], [1]])

    async def test_limits_are_said_and_an_empty_conversation_is_not_listed(self):
        tab, who = await self.signed_in(ANA), identity(ANA)
        await tab.post("/conversas", chave=str(uuid.uuid4()))
        self.assertEqual(await self.titles(tab), [])
        with patch.object(store, "MAX_CONVERSATIONS", 1):
            self.refused(await tab.post("/conversas", chave=str(uuid.uuid4())), 409, "nao_se_aplica")
        conversation = await self.talk("Oi")
        with patch.object(store, "MAX_QUESTIONS", 1), self.assertRaises(Conflict):
            await store.ask(self.database, who, conversation, uuid.uuid4(), "Mais uma")
        with patch.object(store, "MAX_PINNED", 0):
            self.refused(await tab.post(f"/conversas/{conversation}", fixada=True), 409, "nao_se_aplica")


if __name__ == "__main__":
    unittest.main()
