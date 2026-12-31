"""O caminho de uma pesquisa pelo assistente, sem banco: quem pode, o que se junta e o que é dito quando não dá.

O mesmo caminho com o PostgreSQL, e a mudança da decisão no meio, estão em `integration/test_web_search.py`.
"""

import unittest
import uuid
from dataclasses import replace
from unittest.mock import AsyncMock, patch

from test_assistant_engine import NOW, WHO, FakeUse, answered

from app.access.permissions import Permission, Role
from app.assistant import context, tools, web
from app.assistant.conversations import Kind, Whole
from app.assistant.proof import Proof
from app.assistant.tools import Asked, Outcome
from app.websearch import settings
from app.websearch.contracts import Seen, WebUnavailable
from app.websearch.service import Found, Reference
from app.websearch.settings import Mode, NotNow, Origin, WebPolicy

MANUAL = WebPolicy(mode=Mode.MANUAL, version=7)
PAGE = Reference("https://a.com.br/x", "a.com.br", "Códigos", "O erro E21 é bomba travada.", Seen.READ, NOW)
FOUND = Found("erro e21 lavadora", "Busca simulada", True, (PAGE,))
BASE = uuid.uuid4()
QUESTION = "Pesquise na internet o erro E21 da lavadora"


class Service:
    """Confere se ainda pode, como a de verdade, e devolve o que o teste escreveu."""

    def __init__(self, found=FOUND) -> None:
        self.found, self.asked = found, []

    async def look(self, company, words, still):
        self.asked.append(words)
        await still()
        if isinstance(self.found, Exception):
            raise self.found
        return self.found


class WebChatTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.web, self.use, self.policy = Service(), FakeUse(), MANUAL
        self.turn = uuid.uuid4()
        self.reserved = self.replace("reserve", AsyncMock(return_value=self.turn))
        self.standing = self.replace("standing", AsyncMock(return_value=None))
        self.settled = self.replace("settle", AsyncMock())

    def replace(self, name, value):
        changed = patch.object(settings, name, value)
        changed.start()
        self.addCleanup(changed.stop)
        return value

    def asked(self, message: str = QUESTION) -> Asked:
        asked = Asked(self.use, WHO, message, None, NOW, context.Before())
        return replace(asked, web=self.web, policy=self.policy)

    async def answer(self, message: str = QUESTION, continues: bool = False) -> Outcome:
        asked = self.asked(message)
        return await tools.online(await tools.run(web.WEB, {"continua": continues}, asked), asked)

    async def test_what_was_found_is_shown_with_where_it_came_from(self) -> None:
        outcome = await self.answer()
        self.assertEqual(self.web.asked, ["erro e21 lavadora"])
        self.reserved.assert_awaited_once_with(None, WHO, Origin.MANUAL, ["erro", "e21", "lavadora"])
        self.settled.assert_awaited_once_with(None, WHO, self.turn, FOUND)
        self.standing.assert_awaited_once_with(None, WHO, 7)
        whole = outcome.whole
        self.assertEqual((whole.kind, whole.proof.web, whole.detail["fonte"]), (Kind.LOOKUP, 7, "Internet"))
        self.assertIn(web.NOT_CHECKED, whole.body)
        self.assertNotIn("bomba travada", str(whole))  # o que a página diz não fica guardado
        self.assertIn("bomba travada", str(outcome.pages))

    async def test_nothing_leaves_when_it_may_not(self) -> None:
        self.policy = None
        self.assertEqual((await self.answer()).whole.body, web.OFF)
        self.policy, self.use = MANUAL, FakeUse(Role.SELLER)
        self.policy = replace(MANUAL, roles=(Role.OWNER,))
        self.assertEqual((await self.answer()).whole.body, web.REFUSED[NotNow.ROLE])
        self.use, self.web = FakeUse(), None
        self.assertEqual((await self.answer()).whole.body, web.WITHOUT)
        self.reserved.assert_not_awaited()

    async def test_a_message_that_does_not_say_what_to_look_for(self) -> None:
        for message, continues, said in (
            ("O que é o erro E21?", False, "peça com o assunto"),
            ("Pesquise na internet isso", False, "O que devo pesquisar"),
            ("Pesquise na internet o preço de mercado", True, "O que devo pesquisar"),
            ("Pesquise na internet a senha do painel", False, "Não pesquisei"),
            ("Pesquise na internet Beltrano da Silva", False, "Escreva de novo com o aparelho"),
        ):
            with self.subTest(message):
                self.assertIn(said, (await self.answer(message, continues)).whole.body)
        self.reserved.assert_not_awaited()

    async def test_what_stayed_here_is_told(self) -> None:
        outcome = await self.answer("Pesquise na internet o erro E21 da lavadora de Beltrano")
        self.assertEqual(self.web.asked, ["erro e21 lavadora"])
        self.assertEqual(outcome.whole.detail["avisos"], [web.STAYED])
        self.assertNotIn("Beltrano", str(outcome))
        self.assertNotIn("avisos", (await self.answer()).whole.detail)

    async def test_the_reason_for_not_looking_is_said(self) -> None:
        for why in (NotNow.PRIVATE, NotNow.PERSON_DAY, NotNow.COMPANY_DAY):
            self.reserved.return_value = why
            self.assertEqual((await self.answer()).whole.body, web.REFUSED[why])
        self.assertEqual(self.web.asked, [])
        self.settled.assert_not_awaited()

    async def test_a_decision_that_changes_meanwhile_stops_the_answer(self) -> None:
        self.standing.return_value = NotNow.CHANGED
        outcome = await self.answer()
        self.assertEqual((outcome.whole.body, outcome.pages), (web.REFUSED[NotNow.CHANGED], None))
        self.settled.assert_awaited_once_with(None, WHO, self.turn, None)

    async def test_no_engine_answers(self) -> None:
        self.web.found = WebUnavailable("x")
        self.assertEqual((await self.answer()).whole.body, web.FAILED)
        self.settled.assert_awaited_once_with(None, WHO, self.turn, None)

    def house(self) -> Outcome:
        proof = Proof(Permission.USE_CHAT, None, base=BASE)
        detail = {"fonte": "Base técnica"}
        whole = Whole(Kind.LOOKUP, "A base não tem a resposta.", detail, needs=Permission.USE_CHAT, proof=proof)
        return Outcome(whole)

    async def test_what_the_house_said_stays_with_what_came_from_outside(self) -> None:
        both = self.asked("Veja na base técnica e na internet o erro E21 da lavadora")
        outcome = await tools.online(await tools._also_outside(self.house(), both), both)
        self.assertTrue(outcome.whole.body.startswith("A base não tem a resposta. Pesquisei"))
        self.assertEqual(outcome.whole.detail["fonte"], "Base técnica e internet")
        self.assertEqual((outcome.whole.proof.web, outcome.whole.proof.base), (7, BASE))
        self.web.found = WebUnavailable("x")
        body = (await tools.online(await tools._also_outside(self.house(), both), both)).whole.body
        self.assertEqual(body, f"A base não tem a resposta. Enviei “erro e21 lavadora” à busca. {web.FAILED}")
        self.reserved.return_value = NotNow.PERSON_DAY
        body = (await tools.online(await tools._also_outside(self.house(), both), both)).whole.body
        self.assertEqual(body, f"A base não tem a resposta. {web.REFUSED[NotNow.PERSON_DAY]}")
        self.policy = WebPolicy()
        off = self.asked(both.message)
        outcome = await tools._also_outside(self.house(), off)
        self.assertEqual((outcome.search, outcome.whole.body), (None, f"A base não tem a resposta. {web.OFF}"))

    async def test_only_an_automatic_search_goes_without_being_asked(self) -> None:
        message = "O Beltrano quer saber do erro E21 na lavadora"
        self.assertIsNone((await tools._or_outside(self.house(), self.asked(message))).search)
        self.policy = replace(MANUAL, mode=Mode.AUTOMATIC)
        found = (await tools._or_outside(self.house(), self.asked(message))).search
        self.assertEqual((found.words, found.origin, found.stayed), ("erro e21 lavadora", Origin.AUTOMATIC, True))
        nothing = await tools._or_outside(self.house(), self.asked("O Beltrano ligou?"))
        self.assertEqual((await tools.online(nothing, self.asked())).whole, self.house().whole)

    def test_a_search_leaves_nothing_to_continue(self) -> None:
        house = {"consulta": {"ferramenta": tools.PRODUCT}}
        web_only, both = {"referencias": []}, {"referencias": []} | house
        self.assertTrue(context.only_the_web(web_only))
        for detail in (both, house, {}, None):
            self.assertFalse(context.only_the_web(detail))
        turns = [
            answered(1, "a", Kind.LOOKUP, "x", detail=house),
            answered(2, "b", Kind.LOOKUP, "y", detail=web_only),
        ]
        self.assertEqual(context.before(turns), context.Before())


if __name__ == "__main__":
    unittest.main()
