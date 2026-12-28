"""Os limites da lista quando várias abas chegam juntas, uma vaga antes do fim (D10-05).

Uma trava da tabela deixa todas lerem e nenhuma gravar. Só quando todas esperam ela é solta: a corrida acontece sempre.
"""

import asyncio
import subprocess
import sys
import unittest
import uuid
from functools import partial
from pathlib import Path
from unittest.mock import patch

import psycopg
from access_support import HUGO, identity
from session_support import ANA, FABIO, A, B
from test_conversations import ConversationTestCase

from app.assistant import conversations as store
from app.assistant.conversations import Conflict
from app.config import AdminDatabase

TABS = 8
OTHER_PROCESS = """
import asyncio, sys, uuid
from support import test_settings
from access_support import identity
from app.assistant import conversations as store
from app.config import ApiDatabase
from app.database.engine import Database

store.MAX_CONVERSATIONS = 5

async def main():
    database = Database(test_settings(ApiDatabase, sys.argv[1]))
    who = identity(uuid.UUID(sys.argv[2]))
    found = await asyncio.gather(
        *(store.create(database, who, uuid.uuid4()) for _ in range(6)), return_exceptions=True
    )
    await database.close()
    assert all(isinstance(one, uuid.UUID | store.Conflict) for one in found), found

asyncio.run(main())
"""


class ListLimitTests(ConversationTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.databases = self.database, self.open()  # dois processos da API não dividem o mesmo conjunto de conexões

    async def together(self, *calls) -> list:
        """Todas leem antes de qualquer uma gravar."""
        with psycopg.connect(**self.settings(AdminDatabase).connection("trava")) as holder:
            holder.execute("LOCK TABLE conversations IN SHARE MODE")
            tasks = [asyncio.ensure_future(one) for one in calls]
            while self.waiting() < len(tasks):
                self.assertFalse(any(one.done() for one in tasks))
                await asyncio.sleep(0)
        return await asyncio.gather(*tasks, return_exceptions=True)

    def create(self, number: int, who, key: uuid.UUID | None = None):
        return store.create(self.databases[number % 2], who, key or uuid.uuid4())

    def pin(self, number: int, who, conversation: uuid.UUID, pinned: bool = True):
        return store.change(self.databases[number % 2], who, conversation, pinned=pinned)

    def kept(self, more: str = "true") -> int:
        return self.value(f"SELECT count(*) FROM conversations WHERE {more}")  # noqa: S608 (texto do teste)

    def refusals(self, found: list) -> int:
        self.assertEqual([one for one in found if isinstance(one, Exception) and not isinstance(one, Conflict)], [])
        return sum(isinstance(one, Conflict) for one in found)

    async def test_one_place_left_is_given_once(self):
        who = identity(ANA)
        with patch.object(store, "MAX_CONVERSATIONS", 3):
            for _ in range(2):
                await self.create(0, who)
            found = await self.together(*(self.create(number, who) for number in range(TABS)))
            self.assertEqual((self.refusals(found), self.kept()), (TABS - 1, 3))
            # Apagar devolve a vaga, e só uma.
            await store.erase(self.database, who, next(one for one in found if isinstance(one, uuid.UUID)))
            found = await self.together(*(self.create(number, who) for number in range(TABS)))
            self.assertEqual((self.refusals(found), self.kept()), (TABS - 1, 3))

    async def test_the_same_request_from_many_tabs_is_one_conversation(self):
        who, key = identity(ANA), uuid.uuid4()
        with patch.object(store, "MAX_CONVERSATIONS", 1):
            found = await self.together(*(self.create(number, who, key) for number in range(TABS)))
            self.assertEqual((len(set(found)), self.refusals(found), self.kept()), (1, 0, 1))
            self.assertEqual(await self.create(0, who, key), found[0])  # cheio, e o pedido repetido ainda vale

    async def test_one_place_left_to_pin(self):
        who = identity(ANA)
        mine = [await self.create(0, who) for _ in range(TABS + 1)]
        with patch.object(store, "MAX_PINNED", 2):
            await self.pin(0, who, mine.pop())
            found = await self.together(*(self.pin(number, who, one) for number, one in enumerate(mine)))
            self.assertEqual((self.refusals(found), self.kept("pinned_at IS NOT NULL")), (TABS - 1, 2))
            # Fixar de novo a que já está fixada não ocupa outra vaga.
            (pinned,) = [one.id for one in found if not isinstance(one, Exception)]
            self.assertTrue((await self.pin(0, who, pinned)).pinned)
            for release in ({"pinned": False}, {"archived": True}):
                await store.change(self.database, who, pinned, **release)
                found = await self.together(*(self.pin(number, who, one) for number, one in enumerate(mine)))
                self.assertEqual((self.refusals(found), self.kept("pinned_at IS NOT NULL")), (TABS - 1, 2))
                (pinned,) = [one.id for one in found if not isinstance(one, Exception)]

    async def test_other_people_and_the_other_company_do_not_wait(self):
        """Cada lista tem a própria trava. A mesma pessoa em outra empresa é outra lista."""
        people = identity(FABIO), identity(HUGO), identity(FABIO, B)
        async with self.raw(ANA, A) as session:
            await store._hold_the_list(session, identity(ANA))
            for who in people:
                await asyncio.wait_for(self.create(0, who), 30)
            waiting = asyncio.ensure_future(self.create(0, identity(ANA)))
            while not self.waiting():
                self.assertFalse(waiting.done())
                await asyncio.sleep(0)
        self.assertIsInstance(await waiting, uuid.UUID)

    async def test_everything_at_once_has_no_deadlock(self):
        """Criar, fixar, soltar, arquivar, apagar e perguntar, sempre nas mesmas conversas."""
        who = identity(ANA)
        with patch.object(store, "MAX_PINNED", 3), patch.object(store, "MAX_CONVERSATIONS", 12):
            mine = [await self.create(0, who) for _ in range(6)]
            calls = []
            for number, one in enumerate(mine * 3):
                database = self.databases[number % 2]
                calls += [
                    self.pin(number, who, one),
                    self.pin(number, who, one, pinned=False),
                    store.change(database, who, one, archived=True),
                    store.ask(database, who, one, uuid.uuid4(), "Oi"),
                    self.create(number, who),
                ]
            calls += [store.erase(self.database, who, one) for one in mine[:2]]
            found = await asyncio.gather(*calls, return_exceptions=True)
            wrong = [
                one for one in found if isinstance(one, Exception) and not isinstance(one, Conflict | store.NotFound)
            ]
            self.assertEqual(wrong, [])
            self.assertLessEqual(self.kept(), 12)
            self.assertLessEqual(self.kept("pinned_at IS NOT NULL"), 3)

    async def test_two_real_processes(self):
        folder = Path(__file__).parent
        command = [sys.executable, "-c", OTHER_PROCESS, self.name, str(ANA)]
        run = partial(subprocess.run, command, cwd=folder, timeout=60)
        codes = [one.returncode for one in await asyncio.gather(*(asyncio.to_thread(run) for _ in range(2)))]
        self.assertEqual((codes, self.kept()), ([0, 0], 5))


if __name__ == "__main__":
    unittest.main()
