"""A prova do que uma resposta exigiu, quando o acesso muda depois da leitura (D10-01 e D10-02).

Cada mudança acontece em um ponto exato: depois que o Bling respondeu e antes de a resposta sair. Nada espera o relógio.
"""

import asyncio
import re
import unittest
import uuid
from unittest.mock import patch

from access_support import DAVI
from assistant_support import AssistantTestCase, Reading
from session_support import ANA, FABIO, A, B
from test_answers_about_the_store import STOCK, TOTAL, AnswerTestCase
from test_links import DEPOSITO, NORTE
from test_session_routes import Browser

from app.access.links import PlaceKind
from app.access.permissions import Permission
from app.assistant import streaming
from app.assistant.conversations import Kind, Whole
from app.assistant.streaming import Shown
from app.routers.guard import CompanyUse

ORDERS = "Pedidos entre 1 e 7 de dezembro de 2026"
SECRET = "9711"  # a soma dos dois depósitos: só existe em uma resposta com as duas unidades


def without_ids(found: object) -> str:
    """Um identificador sorteado às vezes contém os mesmos quatro algarismos."""
    return re.sub(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", "", str(found))


class AfterTheReadingTests(AnswerTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.products.put("3", "10", "4711")
        self.products.put("3", "20", "5000")
        self.query("INSERT INTO unit_memberships (company_id, user_id, unit_id) VALUES (%s, %s, %s)", A, FABIO, NORTE)

    def then(self, change) -> None:
        """`change` acontece uma vez, logo depois que a leitura inteira terminou, com todas as conferências dela."""
        run, done = CompanyUse.run, []

        async def changed(use, *arguments, **options):
            result = await run(use, *arguments, **options)
            if not done:
                done.append(True)
                await change()
            return result

        replaced = patch.object(CompanyUse, "run", changed)
        replaced.start()
        self.addCleanup(replaced.stop)

    async def asked(self, tab, question: str, *, passing: bool) -> list[tuple[str, dict]]:
        if not passing:
            return (await self.talk(tab, question))[0]
        return await Reading(tab.code, "/conversa-temporaria", {"mensagem": question}).rest()

    def unit(self, person, unit, *, works: bool) -> None:
        self.query(
            "UPDATE unit_memberships SET deactivated_at = CASE WHEN %s THEN NULL ELSE clock_timestamp() END, "
            "updated_at = clock_timestamp() WHERE user_id = %s AND unit_id = %s",
            works,
            person,
            unit,
        )

    async def lost(self) -> None:
        self.unit(FABIO, DEPOSITO, works=False)

    async def lost_and_back(self) -> None:
        self.unit(FABIO, DEPOSITO, works=False)
        self.unit(FABIO, DEPOSITO, works=True)

    async def moved(self) -> None:
        self.query("UPDATE bling_deposit_links SET ended_at = now(), end_reason = 'removed' WHERE external_id = '10'")

    async def moved_and_back(self) -> None:
        await self.moved()
        await self.store("10", DEPOSITO, kind=PlaceKind.DEPOSIT, generation=self.generation())

    async def reconnected(self) -> None:
        self.accounts[A] = 8
        await self.connect(A)

    async def assert_nothing_left(self, events) -> None:
        await streaming.settled()
        end = events[-1][1]["situacao"]
        self.assertEqual(([kind for kind, _ in events], end["texto"], end["detalhes"]), (["inicio", "fim"], None, None))
        self.assertIn(end["estado"], ("interrompida", "falhou"))
        self.assertNotIn(SECRET, without_ids(events))
        self.assertNotIn(SECRET, without_ids(self.query("SELECT * FROM chat_answers")))
        self.assertEqual(self.query("SELECT 1 FROM chat_answers WHERE state = 'done'"), [])
        self.assertEqual(self.query("SELECT 1 FROM chat_temporary_runs"), [])

    async def test_a_stock_read_in_two_units_is_never_of_one(self):
        """O alcance encolheu sem tirar a permissão: a pessoa continua no chat e em uma das unidades."""
        for passing in (False, True):
            for change in (self.lost, self.lost_and_back, self.moved, self.moved_and_back, self.reconnected):
                with self.subTest(change=change.__name__, passing=passing):
                    self.unit(FABIO, DEPOSITO, works=True)
                    for deposit, unit in (("10", DEPOSITO), ("20", NORTE)):
                        await self.store(deposit, unit, kind=PlaceKind.DEPOSIT, generation=self.generation())
                    tab = await self.page(FABIO)
                    self.then(change)
                    await self.assert_nothing_left(await self.asked(tab, STOCK, passing=passing))

    async def test_the_sales_of_another_account_are_not_shown(self):
        for passing in (False, True):
            for question in (ORDERS, TOTAL):
                with self.subTest(question=question, passing=passing):
                    tab = await self.page(ANA)
                    self.then(self.reconnected)
                    await self.assert_nothing_left(await self.asked(tab, question, passing=passing))

    async def test_the_same_code_in_the_other_company_is_not_disturbed(self):
        """A mudança é na empresa A. Quem pergunta na B, no mesmo instante, recebe a resposta dele."""
        tab = await self.page(DAVI, B)
        self.then(self.lost)
        events = await self.asked(tab, STOCK, passing=False)
        self.assertEqual((events[-1][1]["situacao"]["estado"], SECRET in str(events)), ("concluida", True))

    async def test_the_units_kept_are_the_ones_that_were_read(self):
        for person, question, units in (
            (FABIO, STOCK, {DEPOSITO, NORTE}),
            (ANA, STOCK, None),
        ):
            await self.asked(await self.page(person), question, passing=False)
            kept = self.value("SELECT units FROM chat_answers WHERE user_id = %s", person)
            self.assertEqual(kept and set(kept), units)

    async def test_an_answer_already_kept_follows_the_units(self):
        """O que foi entregue não volta. Reler é outro acesso, e exige as duas unidades."""
        tab = await self.page(FABIO)
        conversation = (await tab.post("/conversas", chave=str(uuid.uuid4()))).json()["id"]
        path = f"/conversas/{conversation}"
        await Reading(tab.code, f"{path}/perguntas", {"chave": str(uuid.uuid4()), "mensagem": STOCK}).rest()
        self.assertIn(SECRET, (await tab.get(path)).text)
        self.unit(FABIO, DEPOSITO, works=False)
        self.assertNotIn(SECRET, (await tab.get(path)).text)


class EmissionTests(AssistantTestCase):
    """A transmissão, com uma resposta escrita pelo teste: nada sai antes de a resposta inteira ser aceita."""

    async def answered(self, *steps) -> list[tuple[str, dict]]:
        self.assistant.script = [*steps]
        return await self.ask(await self.new()).rest()

    async def test_the_table_waits_for_the_answer_it_belongs_to(self):
        table = Shown({"linhas": [["SENTINELA"]]})
        needed = Whole(Kind.LOOKUP, "SENTINELA", None, Permission.VIEW_STOCK, frozenset({uuid.uuid4()}))
        self.ana = Browser(self.http, await self.enter(FABIO, A))
        events = await self.answered(table, needed)
        self.assertEqual([kind for kind, _ in events], ["inicio", "fim"])
        self.assertNotIn("SENTINELA", str(events))

    async def test_a_failure_after_the_table_shows_no_table(self):
        with self.assertLogs("uvicorn.error", "ERROR"):
            events = await self.answered(Shown({"linhas": [["SENTINELA"]]}), RuntimeError("falha"))
        self.assertNotIn("SENTINELA", str(events))

    async def test_stopped_or_erased_after_the_table_shows_no_table(self):
        for path in ("/conversas/respostas/{answer}/parada", "/conversas/{conversation}/exclusao"):
            with self.subTest(path=path):
                reached, free = asyncio.Event(), asyncio.Event()

                async def waiting(reached=reached, free=free) -> None:
                    reached.set()
                    await free.wait()

                self.assistant.script = [Shown({"linhas": [["SENTINELA"]]}), waiting, Whole(Kind.GENERAL, "SENTINELA")]
                conversation = await self.new()
                reading = self.ask(conversation)
                _, begun = await reading.event()
                await reached.wait()
                target = path.format(answer=begun["resposta"], conversation=conversation)
                self.assertEqual((await self.ana.post(target)).status_code, 200)
                free.set()
                self.assertNotIn("SENTINELA", str(await reading.rest()))
                await streaming.settled()


if __name__ == "__main__":
    unittest.main()
