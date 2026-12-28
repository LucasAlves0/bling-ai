"""Processos de verdade: worker morto no meio, parada pedida, reinício da API e linha de comando."""

import os
import re
import signal
import socket
import sys
import unittest
import uuid

import httpx
from mail_support import simulator_messages
from support import PROJECT, VARIABLES, ProcessTestCase, eventually

RESULTS = "SELECT count(*) FROM task_results"
STATUS = "SELECT status::text FROM fila.procrastinate_jobs ORDER BY id"
# O sinal que o Ctrl+C ou um serviço enviaria; no Windows, só o Ctrl+Break alcança outro processo.
STOP = signal.CTRL_BREAK_EVENT if sys.platform == "win32" else signal.SIGTERM
# Uma queda. No Linux, o SIGTERM seria um pedido, e o supervisor acertaria em não iniciar outro; no Windows, ele mata.
FALL = signal.SIGTERM if sys.platform == "win32" else signal.SIGKILL


class WorkerProcessTests(ProcessTestCase):
    async def test_killed_worker_does_not_lose_or_repeat_the_task(self):
        self.run_command("app.jobs", "demo", "arquivo", "--chave", "nota", "--paginas", "10", "--segundos", "0.2")
        first, _ = self.start("app.jobs", "worker", "--stalled", "2")
        await eventually(lambda: self.query(STATUS) == [("doing",)])
        self.kill(first)  # sem aviso, como em uma queda de energia
        self.assertEqual((self.query(STATUS), self.value(RESULTS)), ([("doing",)], 0))

        second, log = self.start("app.jobs", "worker", "--stalled", "2")
        await eventually(lambda: self.query(STATUS) == [("succeeded",)], 40)
        self.assertEqual(self.query("SELECT key, result->>'tentativa' FROM task_results"), [("nota", "2")])
        self.assertIn("voltou à fila", log())
        self.assertIsNone(second.poll())

    async def test_stop_request_finishes_the_current_task(self):
        self.run_command("app.jobs", "demo", "arquivo", "--paginas", "10", "--segundos", "0.1")
        worker, log = self.start("app.jobs", "worker")
        await eventually(lambda: self.query(STATUS) == [("doing",)])
        worker.send_signal(STOP)
        self.assertEqual(worker.wait(30), 0, log())
        self.assertEqual(self.query(STATUS), [("succeeded",)])
        self.assertIn("Worker encerrado.", log())

    async def test_commands(self):
        self.assertIn("fila vazia", self.run_command("app.jobs", "status"))
        self.run_command("app.jobs", "demo", "evento", "--chave", "ruim", "--invalido")
        self.assertIn("Já existe", self.run_command("app.jobs", "demo", "evento", "--chave", "ruim"))
        worker, _ = self.start("app.jobs", "worker")
        await eventually(lambda: self.query(STATUS) == [("failed",)])
        self.query("UPDATE fila.procrastinate_jobs SET args = args || '{\"invalido\": false}'")  # causa corrigida
        self.assertIn("de volta à fila", self.run_command("app.jobs", "retry", "1"))
        await eventually(lambda: self.query(STATUS) == [("succeeded",)])
        self.assertIn("Só uma tarefa com falha", self.run_command("app.jobs", "retry", "1"))
        shown = self.run_command("app.jobs", "status", "1")
        self.assertRegex(shown, r"id=1 demo\.evento succeeded")
        self.assertNotIn("ruim", shown)

    async def test_the_supervisor_raises_a_fallen_worker_and_check_tells_the_scheduler(self):
        self.assertIn("nenhum worker em execução", self.run_command("app.jobs", "check", success=False))
        supervisor, log = self.start("app.jobs", "supervise", "--stalled", "2")
        pids = lambda: re.findall(r"PID (\d+)", log())  # noqa: E731
        await eventually(lambda: len(pids()) == 1)
        self.assertIn("Tudo certo", self.run_command("app.jobs", "check"))
        os.kill(int(pids()[0]), FALL)
        await eventually(lambda: len(pids()) == 2, 40)
        self.assertIn("Outro começa em 1 s", log())
        supervisor.send_signal(STOP)
        self.assertEqual(supervisor.wait(40), 0, log())
        self.assertIn("Worker encerrado.", log())
        self.query("DELETE FROM fila.procrastinate_workers")
        self.run_command("app.jobs", "demo", "evento", "--chave", "segredo")
        self.query("UPDATE fila.procrastinate_events SET at = at - interval '1 hour'")
        shown = self.run_command("app.jobs", "check", success=False)
        self.assertIn("1 tarefas esperando", shown)
        self.assertNotIn("segredo", shown)

    async def test_a_worker_whose_supervisor_was_killed_finishes_and_leaves(self):
        """Sem isto, quem recomeçasse o supervisor teria dois workers, e o primeiro ninguém pararia."""
        self.run_command("app.jobs", "demo", "arquivo", "--chave", "nota", "--paginas", "20", "--segundos", "0.1")
        supervisor, log = self.start("app.jobs", "supervise")
        await eventually(lambda: self.query(STATUS) == [("doing",)])
        self.kill(supervisor)
        await eventually(lambda: "Worker encerrado." in log(), 40)
        self.assertEqual(self.query(STATUS), [("succeeded",)])  # terminou a tarefa antes de sair
        await eventually(lambda: self.value("SELECT count(*) FROM fila.procrastinate_workers") == 0, 40)
        self.assertEqual(log().count("PID"), 1)

    async def test_repeating_a_task_when_an_equal_one_waits(self):
        self.run_command("app.jobs", "demo", "evento", "--chave", "chave-reservada")
        self.query("UPDATE fila.procrastinate_jobs SET status = 'failed'")
        self.run_command("app.jobs", "demo", "evento", "--chave", "chave-reservada")
        shown = self.run_command("app.jobs", "retry", "1")
        self.assertIn("Já existe uma tarefa igual esperando", shown)
        self.assertNotIn("reservada", shown)
        self.assertEqual(self.query(STATUS), [("failed",), ("todo",)])

    async def test_missing_tables_are_explained(self):
        self.query("DROP SCHEMA fila CASCADE")
        for command in (("worker",), ("status",), ("demo", "evento")):
            with self.subTest(command=command):
                shown = self.run_command("app.jobs", *command, success=False)
                self.assertIn("alembic upgrade head", shown)
                self.assertNotIn("Traceback", shown)

    async def test_seed_command(self):
        self.assertIn("34 registros", self.run_command("app.database.seed"))
        self.assertIn("já existiam", self.run_command("app.database.seed"))


class MailProcessTests(ProcessTestCase):
    """O comando, a fila, o worker e o SMTP de verdade, até a caixa do simulador."""

    async def activate(self) -> str:
        owner = f"dona-{uuid.uuid4().hex[:8]}@demo.example"
        shown = self.run_command("ops.access", "--project", PROJECT, "create-company", "Loja", "--owner", owner)
        self.assertNotIn("convite#", shown)
        return owner

    async def test_activation_reaches_the_simulator(self):
        owner = await self.activate()
        _, log = self.start("app.jobs", "worker")
        await eventually(lambda: self.query("SELECT delivery FROM outgoing_emails") == [("sent",)], 40)
        (mail,) = simulator_messages(owner)
        found = re.findall(r"http://bling-ai\.localhost:8000/convite#([\w-]{43})", mail["Text"])
        self.assertEqual(len(found), 1)
        self.assertIn(found[0], mail["HTML"])
        self.assertIn("Loja", mail["Text"])
        states = "SELECT state FROM view_invitation(sha256(%s))"
        self.assertEqual(self.query(states, found[0].encode()), [("pending",)])
        for secret in (found[0], owner):
            self.assertNotIn(secret, log())

    async def test_worker_killed_before_the_mail_sends_it_later(self):
        self.environment["MAIL_PORT"] = "1"  # ninguém responde
        owner = await self.activate()
        first, log = self.start("app.jobs", "worker", "--stalled", "2")
        await eventually(lambda: "DeliveryFailed" in log(), 40)
        self.kill(first)
        self.assertEqual(self.query("SELECT delivery FROM outgoing_emails"), [("waiting",)])
        self.query("UPDATE fila.procrastinate_jobs SET scheduled_at = now()")
        self.environment["MAIL_PORT"] = VARIABLES["MAIL_PORT"]
        self.start("app.jobs", "worker", "--stalled", "2")
        await eventually(lambda: self.query("SELECT delivery FROM outgoing_emails") == [("sent",)], 40)
        self.assertEqual(len(simulator_messages(owner)), 1)

    async def test_worker_without_a_valid_sender_does_not_start(self):
        self.environment["MAIL_HOST"] = "smtp.provedor.example"
        shown = self.run_command("app.jobs", "worker", success=False)
        self.assertIn("só o simulador", shown)
        self.assertNotRegex(shown, "Traceback|provedor.example")


class ApiProcessTests(ProcessTestCase):
    @staticmethod
    def free_port() -> int:
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            return server.getsockname()[1]

    async def serve(self, *options: str):
        port = self.free_port()
        process, log = self.start("uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port), *options)
        await eventually(lambda: "Uvicorn running" in log() or process.poll() is not None, 40)
        self.assertIsNone(process.poll(), log())
        return process, log, httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=15, trust_env=False)

    async def test_api_restart_keeps_pending_tasks(self):
        options = "--loop", "app.runtime:new_event_loop"
        first, log, http = await self.serve(*options)
        with http:
            self.assertEqual((http.get("/ready").status_code, http.get("/health").status_code), (200, 200))
        self.run_command("app.jobs", "demo", "evento", "--chave", "pendente")
        first.send_signal(STOP)
        first.wait(20)
        self.assertRegex(log(), re.escape("Application shutdown complete"))

        _, _, http = await self.serve(*options)
        with http:
            self.assertEqual(http.get("/ready").status_code, 200)
            self.assertEqual(self.query(STATUS), [("todo",)])
            self.start("app.jobs", "worker")
            await eventually(lambda: self.query(STATUS) == [("succeeded",)])
            self.assertEqual(http.get("/ready").status_code, 200)

    @unittest.skipUnless(sys.platform == "win32", "só o Windows tem o loop incompatível")
    async def test_windows_default_loop_only_disables_the_database(self):
        _, log, http = await self.serve()
        with http:
            self.assertEqual((http.get("/ready").status_code, http.get("/health").status_code), (503, 200))
        self.assertIn("--loop app.runtime:new_event_loop", log())


if __name__ == "__main__":
    unittest.main()
