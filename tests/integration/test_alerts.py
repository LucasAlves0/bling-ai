"""Os alertas da loja, com o banco real: quando nascem, quem os vê, e tudo o que faz um deles deixar de valer."""

import asyncio
import unittest
import uuid
from datetime import UTC, datetime, timedelta

from access_support import BRUNO, DAVI, HUGO
from sale_support import CANCELLED, DONE, sale
from session_support import ANA, FABIO, A, B
from sqlalchemy import text
from test_links import NORTE
from test_operations import OperationsTestCase

from app.config import WorkerDatabase
from app.database.errors import DatabaseFailure
from app.insights.alerts import alert_chore, evaluate

ALERTS = "/painel/alertas"
RULES_AT = f"{ALERTS}/regras"
NEW = {"tipo": "nova_venda", "titulo": "Venda nova", "para": ["proprietario", "gerente"], "intervalo_minutos": 0}


class AlertTestCase(OperationsTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.link_everything()
        self.ana = await self.tab()
        self.worker = self.open(WorkerDatabase)

    async def post(self, path: str, tab=None, expected=200, **body) -> dict:
        answer = await (tab or self.ana).post(f"{ALERTS}{path}", **body)
        self.assertEqual(answer.status_code, expected, answer.text)
        return answer.json()

    async def rule(self, tab=None, *, on=True, **changes) -> tuple[str, str]:
        """A regra e a versão, já em vigor."""
        version = (await self.post("/regras", tab, **(NEW | changes)))["versao"]
        rule = str(self.value("SELECT rule_id FROM alert_rules WHERE id = %s", version))
        if on:
            await self.post("/regras/simulacao", tab, versao=version)
            await self.post("/regras/ativacao", tab, versao=version)
        return rule, version

    async def seen_by(self, person=ANA, company=A) -> dict:
        answer = await (await self.tab(person, company)).get(ALERTS)
        self.assertEqual(answer.status_code, 200, answer.text)
        return answer.json()

    async def sales(self, person=ANA, company=A) -> list[str]:
        return sorted(one["numero"] for one in (await self.seen_by(person, company))["alertas"])

    def kept(self) -> int:
        return self.value("SELECT count(*) FROM alerts")


class LifeTests(AlertTestCase):
    async def test_nothing_happens_until_everything_is_on(self):
        await self.sell(1)
        rule, version = await self.rule(on=False)
        await evaluate(self.worker)
        # Sem simular, não ativa.
        await self.post("/regras/ativacao", expected=422, versao=version)
        with self.assertRaises(DatabaseFailure):
            async with self.raw(ANA, A) as session:
                await session.execute(text("UPDATE alert_rules SET active_since = now()"))
        found = await self.post("/regras/simulacao", versao=version)
        self.assertEqual((found["encontradas"], found["exemplos"], found["natureza"]), (1, ["1"], "estimativa"))
        self.assertEqual(self.kept(), 0)  # simular não cria nada
        await self.post("/regras/ativacao", versao=version)
        await self.sell(2)
        await evaluate(self.worker)
        self.assertEqual((self.kept(), (await self.seen_by())["ligados"]), (0, False))
        await self.post("/ligacao", ligados=True)
        await self.sell(3)
        await alert_chore().do(self.worker)
        await evaluate(self.worker)  # de novo, e nada se repete
        # As vendas de antes de ligar ficam de fora para sempre.
        self.assertEqual((await self.sales(), self.kept()), (["3"], 1))
        self.assertEqual(self.bling.listings, [])

    async def test_each_kind_and_only_when_it_is_true(self):
        await self.post("/ligacao", ligados=True)
        for tipo, more in (
            ("cancelamento", {}),
            ("valor_alto", {"valor_minimo": "150.50"}),
            ("pedido_parado", {"minutos": 30}),
        ):
            await self.rule(tipo=tipo, titulo=tipo, **more)
        await self.sell(1)  # 150,50: no limite, e aberta
        await self.sell(2, status=CANCELLED)
        await evaluate(self.worker)
        found = sorted((one["tipo"], one["numero"]) for one in (await self.seen_by())["alertas"])
        self.assertEqual(found, [("cancelamento", "2"), ("valor_alto", "1")])
        # Parada só depois do tempo, e só com uma leitura recente do Bling.
        self.query("UPDATE alert_rules SET active_since = now() - interval '3 hours'")
        self.query("UPDATE alert_settings SET enabled_since = now() - interval '3 hours'")
        self.query(
            "UPDATE pos_orders SET created_at = now() - interval '1 hour', last_event_at = now() - interval '1 hour', "
            "changed_at = now() - interval '1 hour', observed_at = now() - interval '45 minutes' WHERE number = '1'"
        )
        await evaluate(self.worker)
        self.assertNotIn("pedido_parado", {one["tipo"] for one in (await self.seen_by())["alertas"]})
        self.query("UPDATE pos_orders SET observed_at = now() WHERE number = '1'")
        await evaluate(self.worker)
        self.assertIn("pedido_parado", {one["tipo"] for one in (await self.seen_by())["alertas"]})
        # A venda andou: o alerta de parada some na mesma hora, sem esperar o worker.
        self.bling.put(sale(1, number="1", status=DONE))
        await self.follow("ev-andou", 1, situacao={"id": int(DONE)})
        self.assertNotIn("pedido_parado", {one["tipo"] for one in (await self.seen_by())["alertas"]})

    async def test_a_sale_in_doubt_never_warns(self):
        await self.post("/ligacao", ligados=True)
        await self.rule()
        await self.follow("sem-resposta", 777)  # o Bling não encontra
        await self.sell(1)
        await evaluate(self.worker)
        self.assertEqual(await self.sales(), ["1"])
        self.query("UPDATE pos_orders SET doubt = 'no_answer' WHERE number = '1'")
        self.assertEqual(await self.sales(), [])

    async def test_going_back_on_never_brings_the_old_ones(self):
        await self.post("/ligacao", ligados=True)
        rule, version = await self.rule()
        await self.sell(1)
        await evaluate(self.worker)
        self.assertEqual(await self.sales(), ["1"])
        await self.post(f"/regras/{rule}/pausa")
        self.assertEqual(await self.sales(), [])  # na mesma hora
        await self.sell(2)
        await evaluate(self.worker)
        await self.post("/regras/ativacao", versao=version)
        await evaluate(self.worker)
        self.assertEqual(await self.sales(), [])
        await self.sell(3)
        await evaluate(self.worker)
        self.assertEqual(await self.sales(), ["3"])
        for on in (False, True):
            await self.post("/ligacao", ligados=on)
            self.assertEqual(await self.sales(), [])
        await evaluate(self.worker)
        self.assertEqual(await self.sales(), [])

    async def test_another_connection_ends_the_alerts_of_the_first(self):
        await self.post("/ligacao", ligados=True)
        await self.rule()
        await self.sell(1)
        await evaluate(self.worker)
        self.query("UPDATE bling_connections SET generation = generation + 1 WHERE company_id = %s", A)
        self.assertEqual(await self.sales(), [])
        self.query("UPDATE bling_connections SET generation = generation - 1 WHERE company_id = %s", A)
        self.assertEqual(await self.sales(), ["1"])
        self.query("UPDATE alerts SET expires_at = now()")
        self.assertEqual(await self.sales(), [])

    async def test_too_many_become_a_count_and_not_a_silence(self):
        await self.post("/ligacao", ligados=True)
        await self.rule(intervalo_minutos=15)
        for order in (1, 2, 3):
            await self.sell(order)
        await self.sell(4, store="102", seller="8")  # outra unidade, outro intervalo
        await evaluate(self.worker)
        found = (await self.seen_by())["alertas"]
        self.assertEqual(sorted((one["unidade"], one["outros"]) for one in found), [("Depósito", 2), ("Norte", 0)])
        # Sessenta por hora na empresa: o que passa disso é contado, e não some.
        self.query(
            "INSERT INTO pos_orders (company_id, connector, generation, order_ref, number, stage, doubt, created_at, "
            "observed_at) SELECT company_id, connector, generation, 'x' || g, 'x' || g, 'open', NULL, now(), now() "
            "FROM pos_orders, generate_series(1, 70) g WHERE number = '1'"
        )
        rapid, _ = await self.rule(titulo="Todas")
        self.query("UPDATE pos_orders SET created_at = clock_timestamp() WHERE order_ref LIKE 'x%%'")
        self.assertEqual(await evaluate(self.worker), 140)  # as duas regras; na primeira, uma e as outras agrupadas
        view = await self.seen_by()
        self.assertEqual(len(view["alertas"]), 60)
        self.assertGreater(view["retidos"], 0)

    async def test_two_workers_at_once_make_one(self):
        await self.post("/ligacao", ligados=True)
        await self.rule()
        for order in range(1, 6):
            await self.sell(order)
        workers = [self.open(WorkerDatabase) for _ in range(4)]
        await asyncio.gather(*(evaluate(worker) for worker in workers))
        self.assertEqual((self.kept(), len(await self.sales())), (5, 5))


class PeopleTests(AlertTestCase):
    async def test_each_person_sees_only_what_they_reach_now(self):
        await self.post("/ligacao", ligados=True)
        await self.rule(titulo="Todos", para=["proprietario", "administrador", "gerente"])
        await self.sell(1)  # Depósito
        await self.sell(2, store="102", seller="8")  # Norte
        await self.sell(3, store="999", seller=None)  # loja que ninguém ligou
        await evaluate(self.worker)
        for person, wanted in ((ANA, ["1", "2", "3"]), (HUGO, ["1", "2", "3"]), (BRUNO, ["2"])):
            with self.subTest(person=person):
                self.assertEqual(await self.sales(person), wanted)
        self.assertEqual((await self.seen_by(DAVI, B))["alertas"], [])
        self.assertEqual((await (await self.tab(FABIO)).get(ALERTS)).status_code, 403)  # vendedor
        # O gerente deixa a unidade, e o alerta some na leitura seguinte, com a mesma linha no banco.
        tab = await self.tab(BRUNO)
        self.query("UPDATE bling_store_links SET ended_at = now(), end_reason = 'removed' WHERE unit_id = %s", NORTE)
        self.assertEqual((await tab.get(ALERTS)).json()["alertas"], [])

    async def test_a_role_that_was_not_chosen_does_not_see(self):
        await self.post("/ligacao", ligados=True)
        await self.rule(para=["proprietario"], unidade=str(NORTE))
        await self.sell(1)
        await self.sell(2, store="102", seller="8")
        await evaluate(self.worker)
        self.assertEqual((await self.sales(), await self.sales(HUGO), await self.sales(BRUNO)), (["2"], [], []))

    async def test_seen_is_of_each_person_and_only_of_what_they_see(self):
        await self.post("/ligacao", ligados=True)
        await self.rule()
        await self.sell(1)
        await self.sell(2, store="102", seller="8")
        await evaluate(self.worker)
        both = [one["id"] for one in (await self.seen_by())["alertas"]]
        await self.post("/vistos", await self.tab(BRUNO), ids=[*both, str(uuid.uuid4())])
        await self.post("/vistos", await self.tab(DAVI, B), ids=both)
        self.assertEqual(self.query("SELECT user_id FROM alert_reads"), [(BRUNO,)])
        self.assertEqual([one["visto"] for one in (await self.seen_by())["alertas"]], [False, False])
        self.assertEqual([one["visto"] for one in (await self.seen_by(BRUNO))["alertas"]], [True])

    async def test_only_the_owner_changes_the_rules_of_their_company(self):
        rule, version = await self.rule()
        for person, company, status in ((HUGO, A, 403), (BRUNO, A, 403), (FABIO, A, 403), (DAVI, B, 422)):
            tab = await self.tab(person, company)
            with self.subTest(person=person, company=company):
                for path, body in (
                    ("/regras", NEW | {"regra": rule}),
                    ("/regras/simulacao", {"versao": version}),
                    ("/regras/ativacao", {"versao": version}),
                    (f"/regras/{rule}/pausa", {}),
                    (f"/regras/{rule}/arquivamento", {}),
                ):
                    await self.post(path, tab, status, **body)
        for person in (HUGO, BRUNO, FABIO):
            tab = await self.tab(person)
            self.assertEqual((await tab.get(RULES_AT)).status_code, 403)
            await self.post("/ligacao", tab, 403, ligados=True)
        self.assertEqual((await (await self.tab(DAVI, B)).get(RULES_AT)).json()["regras"], [])
        await self.post("/regras", await self.tab(DAVI, B), 422, **(NEW | {"unidade": str(NORTE)}))
        self.assertEqual(self.value("SELECT count(*) FROM alert_rules WHERE active_since IS NOT NULL"), 1)

    async def test_the_database_refuses_without_the_application(self):
        await self.post("/ligacao", ligados=True)
        _, version = await self.rule()
        for person, company in ((HUGO, A), (BRUNO, A), (FABIO, A), (None, None)):
            for statement in (
                "SELECT set_alerts(false)",
                f"SELECT activate_alert_rule('{version}')",
                f"SELECT simulate_alert_rule('{version}', 7)",
                "SELECT evaluate_alerts()",
                "SELECT count(*) FROM alerts",
                "SELECT count(*) FROM alert_reads",
            ):
                with self.subTest(person=person, statement=statement), self.assertRaises(DatabaseFailure):
                    async with self.raw(person, company) as session:
                        await session.execute(text(statement))
        async with self.raw(HUGO, A) as session:
            self.assertEqual(await session.scalar(text("SELECT count(*) FROM alert_rules")), 0)


class VersionTests(AlertTestCase):
    async def test_the_old_version_stays_until_the_new_one_is_activated(self):
        await self.post("/ligacao", ligados=True)
        rule, first = await self.rule()
        changes = {"regra": rule, "titulo": "Outro nome", "prioridade": "alta"}
        second = (await self.post("/regras", **(NEW | changes)))["versao"]
        (view,) = (await self.ana.get(RULES_AT)).json()["regras"]
        self.assertEqual((view["atual"]["id"], view["atual"]["numero"], view["em_vigor"]["id"]), (second, 2, first))
        await self.sell(1)
        await evaluate(self.worker)
        self.assertEqual([one["titulo"] for one in (await self.seen_by())["alertas"]], ["Venda nova"])
        await self.post("/regras/simulacao", versao=second)
        await self.post("/regras/ativacao", versao=second)
        self.assertEqual(await self.sales(), [])  # o da versão antiga sai junto com ela
        await self.post("/regras/ativacao", expected=422, versao=first)
        await self.sell(2)
        await evaluate(self.worker)
        (alert,) = (await self.seen_by())["alertas"]
        self.assertEqual((alert["titulo"], alert["alta"], alert["numero"]), ("Outro nome", True, "2"))
        # O tipo não muda: seria outra regra com a história desta.
        changed = NEW | {"regra": rule, "tipo": "cancelamento"}
        await self.post("/regras", expected=422, **changed)
        await self.post(f"/regras/{rule}/arquivamento")
        self.assertEqual((await self.sales(), (await self.ana.get(RULES_AT)).json()["regras"]), ([], []))
        trail = self.query("SELECT action, outcome FROM audit_events WHERE resource_id = %s ORDER BY id", rule)
        done = [action.removeprefix("alert_rule.") for action, outcome in trail if outcome == "succeeded"]
        self.assertEqual(done, ["saved", "activated", "saved", "activated", "archived"])
        self.assertEqual(len(trail) - len(done), 2)  # as duas recusas também ficam registradas

    async def test_an_end_date_and_a_limit_of_rules(self):
        await self.post("/ligacao", ligados=True)
        past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
        _, version = await self.rule(on=False, termina_em=past)
        await self.post("/regras/simulacao", versao=version)
        await self.post("/regras/ativacao", expected=422, versao=version)
        rule, _ = await self.rule(termina_em=(datetime.now(UTC) + timedelta(hours=1)).isoformat())
        await self.sell(1)
        await evaluate(self.worker)
        self.assertEqual(await self.sales(), ["1"])
        self.query("UPDATE alert_rules SET ends_at = now() WHERE rule_id = %s", rule)
        self.assertEqual(await self.sales(), [])
        for number in range(18):
            await self.rule(on=False, titulo=f"Regra {number}")
        await self.post("/regras", expected=422, **NEW)

    async def test_what_does_not_make_sense_is_refused(self):
        for wrong in (
            {"tipo": "valor_alto"},
            {"tipo": "pedido_parado"},
            {"valor_minimo": "10"},
            {"minutos": 10},
            {"tipo": "valor_alto", "valor_minimo": "0"},
            {"para": []},
            {"para": ["vendedor"]},
            {"titulo": "  "},
            {"intervalo_minutos": 1441},
            {"tipo": "estoque_baixo"},
        ):
            with self.subTest(wrong=wrong):
                await self.post("/regras", expected=422, **(NEW | wrong))
        blocked = (await self.ana.get(RULES_AT)).json()["bloqueados"]
        self.assertEqual(set(blocked), {"Estoque baixo", "Meta", "Queda de vendas", "Horário do dia"})


if __name__ == "__main__":
    unittest.main()
