"""A saúde pelas rotas, com o banco real: só a própria empresa, só contagens, e nenhuma consulta ao Bling."""

import unittest

from access_support import BRUNO, DAVI, HUGO
from sale_support import DONE
from session_support import ANA, FABIO, A, B
from sqlalchemy import text
from test_operations import OperationsTestCase

from app.database.errors import DatabaseFailure

PULSE = "INSERT INTO fila.procrastinate_workers (last_heartbeat) VALUES (now() - make_interval(secs => %s))"


class HealthTests(OperationsTestCase):
    async def health(self, person=ANA, company=A, hours=24) -> dict[str, dict]:
        answer = await (await self.tab(person, company)).get(f"/painel/saude?horas={hours}")
        self.assertEqual(answer.status_code, 200, answer.text)
        return {one["id"]: one for one in answer.json()["partes"]}

    async def test_a_quiet_installation_is_not_a_broken_one(self):
        found = await self.health()
        self.assertEqual(found["worker"]["estado"], "indisponivel")
        self.assertEqual({name: found[name]["estado"] for name in ("vendas", "sugestoes", "assistente", "arquivos")},
                         {"vendas": "sem_movimento", "sugestoes": "desligado", "assistente": "desligado",
                          "arquivos": "desligado"})  # fmt: skip
        self.query(PULSE, 5)
        self.assertEqual((await self.health())["worker"]["estado"], "funcionando")
        self.query("UPDATE fila.procrastinate_workers SET last_heartbeat = now() - interval '10 minutes'")
        self.assertEqual((await self.health())["worker"]["estado"], "indisponivel")

    async def test_a_stopped_queue_shows_the_oldest_even_from_before_the_period(self):
        self.query(PULSE, 5)
        await self.sell(1, status=DONE)
        found = (await self.health())["vendas"]
        self.assertEqual((found["estado"], found["total"], found["medidas"]), ("funcionando", 1, 1))
        self.assertIsNone(found["p95_segundos"])  # uma medida não tem cauda
        self.query(
            "UPDATE bling_events SET state = 'pending', outcome = NULL, finished_at = NULL, "
            "received_at = now() - interval '3 hours'"
        )
        found = (await self.health(hours=1))["vendas"]
        self.assertEqual((found["estado"], found["total"], found["esperando"]), ("degradado", 0, 1))
        self.query("DELETE FROM fila.procrastinate_workers")
        self.assertEqual((await self.health(hours=1))["vendas"]["estado"], "indisponivel")

    async def test_a_heartbeat_does_not_hide_a_queue_that_does_not_move(self):
        self.query(PULSE, 5)
        self.query("INSERT INTO fila.procrastinate_jobs (task_name, queue_name) VALUES ('de outra empresa', 'x')")
        self.assertEqual((await self.health())["worker"]["estado"], "funcionando")  # acabou de chegar
        self.query("UPDATE fila.procrastinate_events SET at = now() - interval '10 minutes'")
        self.assertEqual((await self.health())["worker"]["estado"], "indisponivel")
        self.query(
            "INSERT INTO fila.procrastinate_events (job_id, type, at) "
            "SELECT id, 'started', now() FROM fila.procrastinate_jobs"
        )
        self.assertEqual((await self.health())["worker"]["estado"], "degradado")
        shown = await (await self.tab(ANA)).get("/painel/saude")
        self.assertNotIn("de outra empresa", shown.text)

    async def test_old_suggestions_are_not_hidden_by_the_period(self):
        """99 esperando e nenhuma terminada aparecia como "sendo avaliadas", ou sumia depois do período."""
        self.query(PULSE, 5)
        await self.sell(1)
        self.query("INSERT INTO offer_settings (company_id, mode, since) VALUES (%s, 'shadow', now()) "
                   "ON CONFLICT (company_id) DO UPDATE SET mode = 'shadow'", A)  # fmt: skip
        self.query("DELETE FROM offer_decisions")
        self.query(
            "INSERT INTO offer_decisions (company_id, sale_id, claim, revision, event_at, created_at) "
            "SELECT company_id, id, n, 1, now(), now() - interval '3 hours' "
            "FROM pos_orders, generate_series(900, 998) n"
        )
        found = (await self.health(hours=1))["sugestoes"]
        self.assertEqual((found["estado"], found["total"], found["esperando"]), ("indisponivel", 0, 99), found)
        self.assertIsNotNone(found["esperando_desde"])
        self.query("UPDATE offer_decisions SET outcome = 'nenhuma_regra', finished_at = now() WHERE claim = 900")
        self.assertEqual((await self.health(hours=1))["sugestoes"]["estado"], "degradado")  # anda, com atraso
        self.assertEqual((await self.health(DAVI, B))["sugestoes"]["esperando"], 0)

    async def test_failures_have_a_kind_and_nothing_about_the_sale(self):
        for order in range(3):
            await self.follow(f"ev-{order}", 7770 + order)  # o Bling não encontra
        tab = await self.tab(ANA)
        answer = await tab.get("/painel/saude")
        found = {one["id"]: one for one in answer.json()["partes"]}["vendas"]
        self.assertEqual((found["estado"], found["falhas"]), ("degradado", 3), found)
        self.assertEqual(sum(found["tipos_de_falha"].values()), 3)
        self.assertNotIn("7770", answer.text)
        self.assertEqual((len(self.bling.reads), self.bling.listings), (3, []))  # só as dos próprios avisos

    async def test_a_new_connection_asks_for_the_notices_again(self):
        self.reconnect()
        self.assertEqual((await self.health())["vendas"]["estado"], "indisponivel")

    async def test_only_who_runs_the_company_and_only_their_own(self):
        await self.sell(1)
        self.assertEqual((await self.health(HUGO))["vendas"]["total"], 1)
        self.assertEqual((await self.health(DAVI, B))["vendas"]["total"], 0)
        for person in (BRUNO, FABIO):
            self.assertEqual((await (await self.tab(person)).get("/painel/saude")).status_code, 403)
        for person, company in ((BRUNO, A), (FABIO, A), (FABIO, B), (None, None)):
            with self.assertRaises(DatabaseFailure):  # sem passar pela aplicação
                async with self.raw(person, company) as session:
                    await session.execute(text("SELECT * FROM service_health(24)"))
        self.assertEqual((await (await self.tab(ANA)).get("/painel/saude?horas=2")).status_code, 422)


if __name__ == "__main__":
    unittest.main()
