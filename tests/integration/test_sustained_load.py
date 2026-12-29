"""Uso contínuo: pessoas perguntando em um ritmo fixo, com vendas chegando e as sugestões abertas.

As rajadas de `test_session_load.py` mostram o pior instante. Aqui se vê se algo se acumula com o tempo. Quem pergunta
fica em outro processo e fala com a API por HTTP; a API, o worker e o Bling simulado dividem este.

    $env:SUSTAINED_LOAD = "60,20,2,1"  # segundos, pessoas, perguntas por segundo e vendas por segundo
    $env:SUSTAINED_LOAD_REPORT = "sustentada.json"
    .\\.venv\\Scripts\\python.exe -m unittest discover -s tests/integration -p test_sustained_load.py -v
"""

import asyncio
import json
import os
import subprocess
import sys
import time
import unittest
import uuid
from contextlib import nullcontext
from datetime import timedelta
from pathlib import Path

import test_session_load
import uvicorn
from access_support import identity
from app_support import BASE, app
from session_support import ANA, A, B, context_of
from store_support import X, order

from app.http_security import CONTEXT_HEADER, SESSION_COOKIE
from app.offers.metrics import read_report

SECONDS, PEOPLE, RATE, SALES = (float(part) for part in os.environ.get("SUSTAINED_LOAD", "3,4,2,1").split(","))
GENERATOR = Path(__file__).with_name("load_generator.py")
# Uma conversa solta, uma consulta ao estoque e uma pergunta que a aplicação responde sem consultar.
QUESTIONS = ("Oi, tudo bem?", "Tem estoque da peça RET-1?", "Como limpar uma bomba?")


class Quiet(uvicorn.Server):
    def capture_signals(self):
        return nullcontext()  # o Ctrl+C é dos testes


def spread(times: list[float]) -> dict[str, float | int]:
    ordered = sorted(times)
    at = lambda part: round(ordered[min(len(ordered) - 1, int(len(ordered) * part))], 3)  # noqa: E731
    return {"medidas": len(ordered), "p50": at(0.5), "p95": at(0.95), "maximo": round(ordered[-1], 3)}


class SustainedLoadTests(test_session_load.SessionLoadTests):
    test_nobody_receives_what_is_of_another = None

    async def test_nothing_piles_up(self):
        await self.prepare()
        people = await self.people(int(PEOPLE), 1000)
        asyncio.get_running_loop().set_debug(False)
        plan = {
            "seconds": SECONDS,
            "rate": RATE,
            "look_every": max(1.0, min(5.0, SECONDS / 2)),
            "questions": QUESTIONS,
            "people": [
                {
                    "conversation": (await one.tab.post("/conversas", chave=str(uuid.uuid4()))).json()["id"],
                    "headers": {
                        "origin": BASE,
                        "sec-fetch-site": "same-origin",
                        "host": BASE.partition("//")[2],
                        "cookie": f"{SESSION_COOKIE}={one.tab.code}",
                        CONTEXT_HEADER: context_of(one.tab.code),
                    },
                }
                for one in people
            ],
        }
        # Conexões paradas ficam abertas: fechá-las aos 5 s, o padrão, cruzaria com um pedido que o gerador não repete.
        options = {"lifespan": "off", "log_level": "warning", "timeout_keep_alive": 300}
        server = Quiet(uvicorn.Config(app, host="127.0.0.1", port=0, **options))
        serving = asyncio.create_task(server.serve())
        while not server.started:  # noqa: ASYNC110 (o uvicorn não avisa de outro modo)
            await asyncio.sleep(0.05)
        plan["address"] = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
        began, cpu, calls = time.monotonic(), time.process_time(), len(self.fake.log)
        backlog: list[int] = []
        opened: list[int] = []

        async def sell() -> int:
            """Cada venda é de um vendedor, na loja dele, e chega na hora marcada."""
            count = int(SECONDS * SALES)
            for number in range(count):
                await asyncio.sleep(max(0.0, began + number / SALES - time.monotonic()))
                one, sale = people[number % len(people)], 50_000 + number
                self.fake.put(self.accounts[one.company], order(sale, one.seller.code, 101, X))
                self.assertEqual(await self.tell(sale, f"ev-{sale}", one.company), 204)
            return count

        async def work() -> None:
            while True:
                backlog.append(self.waiting_jobs())
                opened.append(self.database_connections())
                await self.work()
                await self.evaluator.catch_up()
                await asyncio.sleep(1)

        working, selling = asyncio.create_task(work()), asyncio.create_task(sell())
        try:
            done = await asyncio.to_thread(
                subprocess.run,
                [sys.executable, str(GENERATOR)],
                input=json.dumps(plan),
                capture_output=True,
                encoding="utf-8",
                timeout=SECONDS + 120,
            )
            sold = await selling
        finally:
            for task in (selling, working):
                task.cancel()
            await asyncio.gather(selling, working, return_exceptions=True)
            server.should_exit = True
            await serving
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        whole, cpu = time.monotonic() - began, time.process_time() - cpu
        await self.work()
        await self.evaluator.catch_up()

        found = json.loads(done.stdout)
        self.assertEqual(found["problems"], [])
        asked = int(SECONDS * RATE)
        states = self.query("SELECT state::text, count(*) FROM chat_answers GROUP BY 1")
        self.assertEqual(states, [("done", asked)])
        # Todo o consumo foi liquidado: nenhuma reserva ficou presa.
        self.assertEqual(self.query("SELECT DISTINCT state::text FROM ai_usage"), [("settled",)])
        self.assertEqual(self.waiting_jobs(), 0)
        # Cada venda deu uma sugestão, a quem a fez, e nenhuma se repetiu.
        got = {number: person for number, person, *_ in self.offered(A) + self.offered(B) if int(number) >= 50_000}
        wanted = {str(50_000 + number): people[number % len(people)].seller.person for number in range(sold)}
        self.assertEqual(got, wanted)
        self.assertEqual(self.value("SELECT count(*) FROM offers"), len(wanted))

        if path := os.environ.get("SUSTAINED_LOAD_REPORT"):
            third = SECONDS / 3
            offers = await read_report(self.database, identity(ANA), timedelta(seconds=whole + 5))
            cost = self.value("SELECT coalesce(sum(cost), 0) FROM ai_usage")
            report = {
                "segundos": round(whole, 1),
                "pessoas": int(PEOPLE),
                "perguntas_por_segundo": RATE,
                "vendas_por_segundo": SALES,
                "processador": round(cpu / whole, 2),  # 1 é um núcleo inteiro
                "consultas_ao_bling": len(self.fake.log) - calls,
                "maior_fila": max(backlog),
                "conexoes_com_o_banco": max(opened),  # as da API e as do worker, vistas uma vez por segundo
                "respostas_por_segundo": round(asked / whole, 2),
                "pedidos": len(found["took"]),
                "erros": len(found["problems"]),
                "custo_simulado": int(cost),
                "sugestoes": {step: vars(one) for step, one in offers.steps.items()},
                "tempos": {
                    name: {
                        "tudo": spread([wait for kind, _, wait in found["took"] if kind == name]),
                        "por_terco": [
                            spread(part)
                            for start in range(3)
                            if (
                                part := [
                                    wait
                                    for kind, at, wait in found["took"]
                                    if kind == name and start * third <= at < (start + 1) * third
                                ]
                            )
                        ],
                    }
                    for name in ("pergunta", "sugestoes")
                },
            }
            content = json.dumps(report, ensure_ascii=False, indent=1, default=str)
            await asyncio.to_thread(Path(path).write_text, content, "utf-8")

    def database_connections(self) -> int:
        return self.value(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid()"
        )

    def waiting_jobs(self) -> int:
        return self.value("SELECT count(*) FROM fila.procrastinate_jobs WHERE status IN ('todo', 'doing')")


if __name__ == "__main__":
    unittest.main()
