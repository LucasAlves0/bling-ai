"""Muitas pessoas ao mesmo tempo, nas duas lojas, com os mesmos códigos em cada uma: ninguém recebe nada de outra.

Cada pessoa tem uma venda, uma palavra que só ela escreveu e as próprias telas. Uma mistura aparece com nome, e não só
como uma contagem errada. Os tempos servem para comparar uma versão com outra neste computador; não são uma garantia.

    $env:SESSION_LOAD = "1,5,10,20,50"; $env:SESSION_LOAD_REPORT = "sessoes.json"
    .\\.venv\\Scripts\\python.exe -m unittest discover -s tests/integration -p test_session_load.py -v
"""

import asyncio
import json
import os
import time
import unittest
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

from access_support import DAVI
from app_support import app
from assistant_support import Reading
from session_support import ANA, A, B, approve, context_of
from store_support import Seller, StoreTestCase, X, order
from test_links import DEPOSITO, SUL
from test_session_routes import Browser

from app.access.links import PlaceKind
from app.assistant import streaming
from app.assistant.engine import ChatAssistant
from app.assistant.simulated import SimulatedProvider
from app.config import WorkerDatabase
from app.insights.alerts import evaluate
from app.offers.settings import Mode

SIZES = [int(size) for size in os.environ.get("SESSION_LOAD", "1,5").split(",")]
OWNERS = {A: ANA, B: DAVI}


@dataclass(frozen=True)
class Person:
    company: uuid.UUID
    seller: Seller
    tab: Browser
    sale: int
    word: str


class SessionLoadTests(StoreTestCase):
    async def prepare(self) -> None:
        changed = patch.object(app.state, "assistant", ChatAssistant([SimulatedProvider()], self.products))
        changed.start()
        self.addCleanup(changed.stop)
        self.addAsyncCleanup(streaming.settled)
        self.stocked("10")
        for company, unit in ((A, DEPOSITO), (B, SUL)):
            await self.store("101", unit, OWNERS[company], company)
            await self.store("10", unit, OWNERS[company], company, kind=PlaceKind.DEPOSIT)
            await self.rule(company)
            await self.turn(Mode.LIVE, company)
            approve(self, company)

    async def people(self, count: int, first: int) -> list[Person]:
        """Metade em cada loja. O vendedor e a venda têm o mesmo código nas duas."""
        found = []
        for number in range(count):
            company, unit = ((A, DEPOSITO), (B, SUL))[number % 2]
            pair = first + number // 2
            person = self.hire(first + number, unit, company)
            seller = await self.seat(person, unit, pair, 101, company)
            self.fake.put(self.accounts[company], order(pair, pair, 101, X))
            tab = Browser(self.http, seller.session)
            context_of(tab.code)  # antes de medir: a página já o sabe, e aqui ele custa uma conexão
            found.append(Person(company, seller, tab, pair, f"palavra{uuid.uuid4().hex[:10]}"))
        return found

    async def day(self, one: Person, took: dict[str, list[float]], problems: Counter) -> str:
        """O que uma pessoa faz em sequência. Devolve a conversa dela."""

        async def step(name: str, call):
            began = time.monotonic()
            answer = await call
            took[name].append(time.monotonic() - began)
            return answer

        async def read(name: str, path: str) -> dict:
            answer = await step(name, one.tab.get(path))
            if answer.status_code != 200:
                problems[f"{name}: {answer.status_code}"] += 1
                return defaultdict(list)
            return answer.json()

        for name, path, key, field in (
            ("sugestoes", "/sugestoes", "sugestoes", "venda"),
            ("central", "/operacoes", "vendas", "numero"),
        ):
            shown = [row[field] for row in (await read(name, path))[key]]
            if shown != [str(9000 + one.sale)]:
                problems[f"{name}: vendas trocadas"] += 1
        conversation = (await step("nova conversa", one.tab.post("/conversas", chave=str(uuid.uuid4())))).json()["id"]
        for question in (f"Oi, {one.word}", f"Como limpar uma bomba? {one.word}"):
            body = {"chave": str(uuid.uuid4()), "mensagem": question}
            reading = Reading(one.tab.code, f"/conversas/{conversation}/perguntas", body)
            events = await step("pergunta", reading.rest())
            if not events or events[-1][0] != "fim" or events[-1][1]["situacao"]["estado"] != "concluida":
                problems["pergunta sem resposta"] += 1
        kept = await read("historico", f"/conversas/{conversation}")
        said = [turn["pergunta"] for turn in kept["perguntas"]]
        if len(said) != 2 or not all(one.word in text for text in said):
            problems["historico trocado"] += 1
        return conversation

    async def test_nobody_receives_what_is_of_another(self):
        await self.prepare()
        asyncio.get_running_loop().set_debug(False)
        report = []
        for turn, size in enumerate(SIZES, 1):
            with self.subTest(sessions=size):
                people = await self.people(size, turn * 1000)
                answers = await asyncio.gather(
                    *(self.tell(one.sale, f"ev-{one.sale}", one.company) for one in people for _ in range(2))
                )
                self.assertEqual(set(answers), {204})
                await self.work()
                await self.evaluator.catch_up()
                took: dict[str, list[float]] = defaultdict(list)
                problems: Counter[str] = Counter()
                began = time.monotonic()
                conversations = await asyncio.gather(*(self.day(one, took, problems) for one in people))
                whole = time.monotonic() - began
                self.assertEqual(problems, Counter())
                self.assertEqual(len(set(conversations)), size)
                # A palavra de cada um está só nas perguntas dele.
                for one, conversation in zip(people, conversations, strict=True):
                    owner = self.query(
                        "SELECT DISTINCT company_id, user_id, conversation_id::text FROM chat_questions "
                        "WHERE body LIKE %s",
                        f"%{one.word}%",
                    )
                    self.assertEqual(owner, [(one.company, one.seller.person, conversation)])
                # E a conversa do vizinho não existe para ninguém.
                refused = await asyncio.gather(
                    *(one.tab.get(f"/conversas/{conversations[index - 1]}") for index, one in enumerate(people))
                )
                self.assertEqual({one.status_code for one in refused}, {404} if size > 1 else {200})
                report.append(
                    {
                        "sessoes": size,
                        "segundos": round(whole, 1),
                        "problemas": 0,
                        "tempos": {
                            name: {
                                "medidas": len(times),
                                "p50": round(sorted(times)[len(times) // 2], 3),
                                "p95": round(sorted(times)[int(len(times) * 0.95)], 3) if len(times) >= 20 else None,
                                "maximo": round(max(times), 3),
                            }
                            for name, times in took.items()
                        },
                    }
                )
        self.assertEqual(await evaluate(self.open(WorkerDatabase)), 0)  # os alertas continuam desligados
        spent = self.query("SELECT company_id, count(*), count(DISTINCT user_id) FROM ai_usage GROUP BY 1")
        self.assertEqual(sum(calls for _, calls, _ in spent), 2 * sum(SIZES))
        self.assertEqual(sum(people for _, _, people in spent), sum(SIZES))
        if path := os.environ.get("SESSION_LOAD_REPORT"):
            content = json.dumps(report, ensure_ascii=False, indent=1)
            await asyncio.to_thread(Path(path).write_text, content, "utf-8")


if __name__ == "__main__":
    unittest.main()
