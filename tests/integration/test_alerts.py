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


class GroupTests(AlertTestCase):
    """Uma venda agrupada é conferida sozinha: ela não depende da que chegou antes, nem é contada para quem não a vê."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.post("/ligacao", ligados=True)
        self.rule_id, self.version = await self.rule(intervalo_minutos=60)
        for order in (1, 2, 3):
            await self.sell(order)
            await evaluate(self.worker)
        self.assertEqual(await self.shown(), [("Depósito", "1", 2)])

    async def shown(self, person=ANA, company=A) -> list[tuple]:
        found = (await self.seen_by(person, company))["alertas"]
        return sorted((one["unidade"], one["numero"], one["outros"]) for one in found)

    def sale(self, number: int, **values) -> None:
        for name, value in values.items():
            self.query(f"UPDATE pos_orders SET {name} = %s WHERE number = %s", value, str(number))  # noqa: S608

    async def test_the_others_stay_when_the_first_no_longer_applies(self):
        for change, back in (
            ({"stage": "cancelled"}, {"stage": "open"}),
            ({"doubt": "no_answer"}, {"doubt": None}),
            ({"generation": 99}, {"generation": 1}),
        ):
            with self.subTest(change=change):
                self.sale(1, **change)
                self.assertEqual(await self.shown(), [("Depósito", "2", 1)])
                await evaluate(self.worker)  # e o worker não cria outro no lugar
                self.assertEqual((await self.shown(), self.kept()), ([("Depósito", "2", 1)], 3))
                self.sale(1, **back)
                self.assertEqual(await self.shown(), [("Depósito", "1", 2)])
        for number, left in ((2, [("Depósito", "1", 1)]), (1, [("Depósito", "3", 0)]), (3, [])):
            self.sale(number, stage="cancelled")
            self.assertEqual(await self.shown(), left)

    async def test_a_count_never_says_what_happens_in_another_unit(self):
        self.sale(1, store_ref="102")  # a primeira foi para o Norte, que é do Bruno
        self.assertEqual(await self.shown(BRUNO), [("Norte", "1", 0)])
        self.assertEqual(await self.shown(), [("Depósito", "2", 1), ("Norte", "1", 0)])
        self.sale(1, store_ref="101")
        self.sale(3, store_ref="102")  # e agora uma das agrupadas
        self.assertEqual(await self.shown(BRUNO), [("Norte", "3", 0)])
        self.assertEqual(await self.shown(), [("Depósito", "1", 1), ("Norte", "3", 0)])

    async def test_a_link_that_moved_takes_its_sales_along(self):
        self.query("UPDATE bling_store_links SET unit_id = %s WHERE external_id = '101'", NORTE)
        self.assertEqual(await self.shown(BRUNO), [("Norte", "1", 2)])
        self.query("UPDATE bling_store_links SET ended_at = now(), end_reason = 'removed' WHERE external_id = '101'")
        self.assertEqual((await self.shown(BRUNO), await self.shown(ANA)), ([], [(None, "1", 2)]))

    async def test_each_one_expires_on_its_own(self):
        self.query("UPDATE alerts SET expires_at = now() WHERE grouped_into IS NULL")
        self.assertEqual(await self.shown(), [("Depósito", "2", 1)])

    async def test_nothing_old_comes_back(self):
        for off, on in (
            ((f"/regras/{self.rule_id}/pausa", {}), ("/regras/ativacao", {"versao": self.version})),
            (("/ligacao", {"ligados": False}), ("/ligacao", {"ligados": True})),
        ):
            await self.post(off[0], **off[1])
            self.assertEqual(await self.shown(), [])
            await self.post(on[0], **on[1])
            self.sale(1, stage="cancelled")  # sem a primeira, as outras também não voltam
            await evaluate(self.worker)
            self.assertEqual(await self.shown(), [])
        await self.sell(4)
        await evaluate(self.worker)
        self.assertEqual(await self.shown(), [("Depósito", "4", 0)])

    async def test_another_version_does_not_inherit_the_group(self):
        second = (await self.post("/regras", **(NEW | {"regra": self.rule_id, "titulo": "Outra"})))["versao"]
        await self.post("/regras/simulacao", versao=second)
        await self.post("/regras/ativacao", versao=second)
        self.sale(1, stage="cancelled")
        await evaluate(self.worker)
        self.assertEqual(await self.shown(), [])

    async def test_seen_is_of_everything_the_person_was_told(self):
        (told,) = (await self.seen_by())["alertas"]
        await self.post("/vistos", ids=[told["id"]])
        await self.sell(4)
        await evaluate(self.worker)
        self.sale(1, stage="cancelled")
        (left,) = (await self.seen_by())["alertas"]
        self.assertEqual((left["numero"], left["outros"], left["visto"]), ("2", 2, True))
        for number in (2, 3):
            self.sale(number, stage="cancelled")
        (left,) = (await self.seen_by())["alertas"]
        self.assertEqual((left["numero"], left["visto"]), ("4", False))  # desta ninguém tinha falado
        self.assertEqual({user for (user,) in self.query("SELECT user_id FROM alert_reads")}, {ANA})

    async def test_a_new_one_waits_its_turn_even_without_the_first(self):
        """O intervalo da regra continua valendo: a que entrou agora se junta às que restaram."""
        self.sale(1, stage="cancelled")
        await self.sell(4)
        await evaluate(self.worker)
        self.assertEqual(await self.shown(), [("Depósito", "2", 2)])

    async def test_the_same_codes_in_the_other_company_change_nothing(self):
        self.query(
            "INSERT INTO pos_orders (company_id, connector, generation, order_ref, number, store_ref, stage, "
            "created_at, observed_at) SELECT %s, connector, generation, order_ref, number, store_ref, 'cancelled', "
            "now(), now() "
            "FROM pos_orders WHERE company_id = %s",
            B,
            A,
        )
        self.assertEqual((await self.shown(), await self.shown(DAVI, B)), ([("Depósito", "1", 2)], []))

    async def test_a_pause_in_the_middle_of_the_evaluation(self):
        """O worker e quem administra ao mesmo tempo, dez vezes: o que vale é a leitura, e ela diz não."""
        for order in range(4, 14):
            await self.sell(order)
            pausing = self.post(f"/regras/{self.rule_id}/pausa")
            await asyncio.gather(evaluate(self.worker), pausing, evaluate(self.open(WorkerDatabase)))
            self.assertEqual(await self.shown(), [])
            await self.post("/regras/ativacao", versao=self.version)
        repeated = "SELECT 1 FROM alerts GROUP BY rule_id, sale_id, occurrence HAVING count(*) > 1"
        self.assertEqual(self.query(repeated), [])

    async def test_what_was_held_is_counted_whole(self):
        """Trezentas retidas são trezentas, e as de outra unidade não entram na conta de quem não as alcança."""
        self.query(
            "INSERT INTO pos_orders (company_id, connector, generation, order_ref, number, store_ref, stage, doubt, "
            "created_at, observed_at) SELECT company_id, connector, generation, 'x' || g, 'x' || g, CASE WHEN g <= 40 "
            "THEN '102' ELSE store_ref END, 'open', NULL, now(), now() FROM pos_orders, generate_series(1, 300) g "
            "WHERE number = '1'"
        )
        self.query(
            "INSERT INTO alerts (company_id, rule_id, version_id, sale_id, occurrence, happened_at, held, created_at, "
            "expires_at) SELECT a.company_id, a.rule_id, a.version_id, o.id, 0, now(), true, now(), "
            "now() + interval '1 hour' FROM alerts a, pos_orders o WHERE a.grouped_into IS NULL AND o.number LIKE 'x%%'"
        )
        for person, held, shown in ((ANA, 300, 1), (BRUNO, 40, 0)):
            view = await self.seen_by(person)
            self.assertEqual((view["retidos"], len(view["alertas"])), (held, shown))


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
