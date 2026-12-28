"""As vendas acompanhadas, com PostgreSQL real, vários workers e um Bling simulado."""

import asyncio
import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from access_support import DAVI
from bling_support import SalesBling, text_result
from pos_support import message
from sale_support import CANCELLED, DONE, OPEN, PUMP, SEAL, STRANGE, IntakeTestCase, sale
from session_support import SETTINGS, A, B
from sqlalchemy import text
from test_bling_storage import KEY, StorageTestCase, access, settings

from app.access.context import SERVICE, Identity, service_transaction
from app.config import ApiDatabase, WorkerDatabase
from app.integrations.resilience import BlingLimited, Pace
from app.mcp_auth import AuthorizationRequired, ConnectionChanged
from app.pos.projection import BlingSales, ListedSale, Place, StaleDetail
from app.pos.worker import housekeeping, service_connections

SALE = "stage", "doubt", "seller_ref", "store_ref", "status_ref", "revision"


class ProjectionTestCase(IntakeTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.publish_rules()

    async def arrive(self, name="ev-1", order=501, kind="order.updated", **changes):
        self.assertEqual(await self.send(message(order, name, kind, **changes)), 204)
        return self.event(name)

    async def follow(self, name="ev-1", order=501, kind="order.updated", projection=None, **changes) -> None:
        await (projection or self.projection).follow(await self.arrive(name, order, kind, **changes))

    def sale(self, *columns, order="501", company=A, generation=1) -> tuple | None:
        found = self.query(
            f"SELECT {', '.join(columns or SALE)} FROM pos_orders "  # noqa: S608 (nomes daqui)
            "WHERE company_id = %s AND order_ref = %s AND generation = %s",
            company,
            order,
            generation,
        )
        return found[0] if found else None

    def late(self, order="501", minutes=20) -> None:
        """Como se o tempo tivesse passado."""
        ago = f"interval '{minutes} minutes'"
        self.query(
            f"UPDATE pos_orders SET due_at = due_at - {ago}, retry_at = retry_at - {ago}, "  # noqa: S608
            f"changed_at = changed_at - {ago} WHERE order_ref = %s",
            order,
        )
        self.query(
            f"UPDATE bling_events SET received_at = received_at - {ago} WHERE order_ref = %s",  # noqa: S608
            order,
        )


class FollowTests(ProjectionTestCase):
    async def test_keeps_what_bling_answered_and_not_what_the_event_said(self):
        self.bling.put(sale(items=(PUMP, SEAL)))
        await self.follow()
        self.assertEqual(self.sale(), ("open", None, "7", "101", OPEN, 1))
        items, total, waiting, rules = self.sale("items", "total", "waiting_since", "rules_number")
        self.assertEqual([(item["produto"], item["quantidade"]) for item in items], [("31", "1"), ("32", "1")])
        self.assertEqual((total, waiting, rules), (Decimal("150.5"), None, 1))
        self.assertEqual(self.events()[0][1:], ("done", "applied", 1))

    async def test_each_status_is_read_by_the_rules_of_the_company(self):
        for number, (status, stage) in enumerate(
            ((OPEN, "open"), (DONE, "finished"), (CANCELLED, "cancelled"), (STRANGE, "unknown"), (None, "unknown")), 1
        ):
            self.bling.put(sale(number, status=status))
            await self.follow(f"ev-{number}", number, situacao=status and {"id": int(status)})
            self.assertEqual(self.sale("stage", "due_at", order=str(number))[0], stage)
            # Uma venda parada é conferida em minutos. Uma terminada, uma vez, horas depois: ainda pode ser editada.
            soon = "SELECT due_at < now() + interval '1 hour' FROM pos_orders WHERE order_ref = %s"
            self.assertEqual(self.value(soon, str(number)), stage in ("open", "unknown"))

    async def test_many_events_of_one_order_need_one_read(self):
        for number in range(1, 5):
            await self.arrive(f"ev-{number}")
        for name in ("ev-3", "ev-1", "ev-2", "ev-4"):
            await self.projection.follow(self.event(name))
        self.assertEqual(len(self.bling.reads), 1)
        self.assertEqual([row[1:3] for row in self.events()], [("done", "applied")] * 4)
        first, last = self.sale("first_event_at", "last_event_at")
        self.assertLess(first, last)  # juntar não esconde há quanto tempo a venda espera

    async def test_a_changed_seller_store_or_item_is_a_new_revision(self):
        await self.follow()
        changes = (
            ({"seller": "8"}, {"vendedor": {"id": 8}}),
            ({"seller": "8", "store": "102"}, {"vendedor": {"id": 8}, "loja": {"id": 102}}),
            ({"seller": "8", "store": "102", "items": (PUMP, SEAL)}, {"vendedor": {"id": 8}, "loja": {"id": 102}}),
            ({"seller": "8", "store": "102", "items": ()}, {"vendedor": {"id": 8}, "loja": {"id": 102}}),
        )
        for number, (answer, event) in enumerate(changes, 2):
            self.bling.put(sale(**answer))
            await self.follow(f"ev-{number}", **event)
            self.assertEqual(self.sale("revision")[0], number)
        await self.follow("igual", vendedor={"id": 8}, loja={"id": 102})
        self.assertEqual(self.sale("revision", "items"), (5, []))  # nada mudou, e o item removido não volta


class DoubtTests(ProjectionTestCase):
    async def test_a_detail_behind_the_event_is_a_doubt_until_it_catches_up(self):
        with self.assertRaises(StaleDetail):
            await self.follow(vendedor={"id": 8})
        self.assertEqual(self.sale("doubt", "seller_ref"), ("stale_detail", "7"))
        self.assertEqual(self.events()[0][1], "pending")
        self.assertIsNotNone(self.sale("waiting_since")[0])
        self.bling.put(sale(seller="8"))
        await self.projection.follow(self.event("ev-1"))
        self.assertEqual(self.sale("doubt", "seller_ref"), (None, "8"))

    async def test_after_a_while_what_bling_answers_is_the_truth(self):
        """O aviso com o vendedor 8 foi o último a chegar, e mesmo assim o Bling insiste no 7."""
        with self.assertRaises(StaleDetail):
            await self.follow(vendedor={"id": 8})
        self.assertEqual(await self.projection.check_due(), 0)  # ainda não está na hora
        self.late()
        self.assertEqual(await self.projection.check_due(), 1)
        self.assertEqual(self.sale("doubt", "seller_ref"), (None, "7"))
        self.assertEqual(self.events()[0][1], "done")

    async def test_events_out_of_order_do_not_win_over_the_newest(self):
        """O mais novo diz vendedor 8, e o Bling concorda. O antigo, que chega depois, não cria dúvida."""
        self.bling.put(sale(seller="8"))
        await self.follow("novo", vendedor={"id": 8}, ago=5)
        await self.follow("antigo", vendedor={"id": 7}, ago=60)
        self.assertEqual(self.sale("doubt", "seller_ref", "revision"), (None, "8", 1))

    async def test_an_order_that_bling_does_not_find_is_not_a_deleted_one(self):
        await self.follow(order=777)
        self.assertEqual(self.sale("stage", "doubt", order="777"), ("unknown", "missing"))

    async def test_no_answer_is_a_doubt_and_the_attempts_end(self):
        self.bling.put(AuthorizationRequired(), order="501")
        event = await self.arrive()
        for _ in range(9):
            with self.assertRaises(AuthorizationRequired):
                await self.projection.follow(event)
            self.late(minutes=6 * 60)
        self.assertEqual(self.sale("doubt", "failures"), ("no_answer", 9))
        self.assertEqual(self.events()[0][1], "pending")
        with self.assertRaises(AuthorizationRequired):
            await self.projection.follow(event)
        self.assertEqual((self.events()[0][1:3], self.sale("due_at")[0]), (("failed", "no_answer"), None))
        again = await self.arrive("ev-2")  # um aviso novo recomeça a contagem, mesmo que o Bling ainda não responda
        with self.assertRaises(AuthorizationRequired):
            await self.projection.follow(again)
        self.assertEqual((self.sale("failures"), self.events()[1][1]), ((1,), "pending"))
        self.assertIsNotNone(self.sale("due_at")[0])
        self.bling.put(sale())
        await self.projection.follow(again)
        self.assertEqual(self.sale("stage", "doubt", "failures", "retry_at"), ("open", None, 0, None))

    async def test_the_quick_tries_of_one_task_are_one_failure(self):
        """Meio minuto sem resposta adiava a releitura em 80 minutos, e dois avisos a abandonavam (#191)."""
        self.bling.put(AuthorizationRequired(), order="501")
        for name in ("ev-1", "ev-2", "ev-3"):
            event = await self.arrive(name)
            for _ in range(5):
                with self.assertRaises(AuthorizationRequired):
                    await self.projection.follow(event)
        wait = "SELECT extract(epoch FROM due_at - now()) FROM pos_orders"
        self.assertEqual(self.sale("failures"), (1,))
        self.assertLessEqual(self.value(wait), 300)
        self.late(minutes=6)
        with self.assertLogs("app.jobs", "WARNING"):
            await self.projection.check_due()
        self.assertEqual(self.sale("failures"), (2,))
        self.assertTrue(500 < self.value(wait) <= 600)  # a espera cresce de uma rodada para a outra
        self.bling.put(sale())
        self.late(minutes=11)
        self.assertEqual(await self.projection.check_due(), 1)
        self.assertEqual((self.sale("doubt", "failures"), {row[1] for row in self.events()}), ((None, 0), {"done"}))


class DeletionTests(ProjectionTestCase):
    async def test_nothing_brings_a_deleted_sale_back(self):
        await self.follow()
        await self.follow("exclusao", kind="order.deleted")
        self.assertEqual(self.sale("stage", "revision"), ("deleted", 2))
        reads = len(self.bling.reads)
        await self.follow("atrasado", ago=30)
        await self.follow("depois", ago=-60)  # o relógio do Bling pode estar adiantado
        self.query("UPDATE pos_orders SET due_at = now()")
        await self.projection.check_due()
        self.assertEqual((self.sale("stage", "revision"), len(self.bling.reads)), (("deleted", 2), reads))
        self.assertEqual(
            [row[2] for row in self.events()], ["applied", "deleted", "already_deleted", "already_deleted"]
        )

    async def test_a_deletion_that_arrives_first_or_together_needs_no_read(self):
        await self.arrive("mudou")
        await self.follow("exclusao", kind="order.deleted")
        self.assertEqual((self.sale("stage"), self.bling.reads), (("deleted",), []))

    async def test_a_deletion_during_a_read_wins(self):
        gate = self.bling.gates[1] = asyncio.Event()
        reading = asyncio.create_task(self.follow())
        await self.bling.reached()
        await self.follow("exclusao", kind="order.deleted")
        gate.set()
        await reading
        self.assertEqual(self.sale("stage", "items"), ("deleted", []))


class ConcurrencyTests(ProjectionTestCase):
    async def test_an_old_answer_does_not_undo_a_newer_one(self):
        gate = self.bling.gates[1] = asyncio.Event()
        slow = asyncio.create_task(self.follow())
        await self.bling.reached()
        self.bling.put(sale(status=DONE))
        await self.follow("ev-2", projection=self.new_projection(), situacao={"id": int(DONE)})
        gate.set()
        await slow
        self.assertEqual(self.sale("stage", "revision", "claims", "applied"), ("finished", 1, 2, 2))
        self.assertEqual([row[1] for row in self.events()], ["done", "done"])

    async def test_two_workers_share_many_events_without_losing_or_repeating(self):
        for order in range(1, 7):
            self.bling.put(sale(order))
            for number in range(1, 4):
                await self.arrive(f"ev-{order}-{number}", order)
        await self.work(self.projection, self.new_projection())
        self.assertEqual({row[1:3] for row in self.events()}, {("done", "applied")})
        self.assertEqual(self.query("SELECT count(*), min(revision), max(revision) FROM pos_orders"), [(6, 1, 1)])
        versions = self.query("SELECT version FROM pos_orders ORDER BY version")
        self.assertEqual(len({row[0] for row in versions}), 6)
        self.assertEqual(self.value("SELECT version FROM pos_companies"), versions[-1][0])

    async def test_a_worker_that_dies_before_or_after_writing_loses_nothing(self):
        class Dead(BaseException):
            """O processo acabou: nada depois disto roda."""

        event = await self.arrive()
        self.bling.put(Dead(), order="501")
        with self.assertRaises(Dead):
            await self.projection.follow(event)
        self.assertEqual((self.sale("stage", "doubt"), self.events()[0][1]), (("unknown", "not_read"), "pending"))
        self.bling.put(sale())
        await self.projection.follow(event)
        # Gravou a venda e morreu antes de dizer à fila: a tarefa volta, e não há o que refazer.
        await self.projection.follow(event)
        self.assertEqual((self.sale("stage", "revision", "claims"), len(self.bling.reads)), (("open", 1, 2), 2))


class ConnectionTests(ProjectionTestCase):
    async def test_an_old_event_is_never_read_with_the_new_connection(self):
        event = await self.arrive()
        self.reconnect()
        self.mine = await self.source()
        await self.projection.follow(event)
        self.assertEqual((self.bling.reads, self.sale(generation=1)), ([], None))
        await self.follow("nova")
        self.assertEqual([place.generation for place, _ in self.bling.reads], [2])
        self.assertEqual([row[1:3] for row in self.events()], [("ignored", "old_connection"), ("done", "applied")])

    async def test_a_reconnection_during_the_read_throws_the_answer_away(self):
        gate = self.bling.gates[1] = asyncio.Event()
        reading = asyncio.create_task(self.follow())
        await self.bling.reached()
        self.reconnect()
        gate.set()
        await reading
        self.assertEqual(self.sale("stage", "revision"), ("unknown", 0))
        self.assertEqual(self.events()[0][1:3], ("ignored", "old_connection"))

    async def test_equal_codes_of_two_companies_stay_apart(self):
        self.publish_rules(B, DAVI)
        theirs = await self.source(DAVI, B, "conta-ficticia-2", "outro-segredo")
        self.bling.put(sale(seller="70", status=DONE), company=B)
        await self.follow()
        other = message(501, "ev-b", vendedor={"id": 70}, situacao={"id": 9}) | {"companyId": "conta-ficticia-2"}
        self.assertEqual(await self.send(other, theirs, "outro-segredo"), 204)
        await self.projection.follow(self.event("ev-b"))
        self.assertEqual((self.sale("stage", "seller_ref"), self.sale("stage", "seller_ref", company=B)),
                         (("open", "7"), ("finished", "70")))  # fmt: skip


class ReconciliationTests(ProjectionTestCase):
    async def test_an_open_sale_is_checked_even_without_events(self):
        await self.follow()
        self.bling.put(sale(status=DONE))
        self.late()
        self.assertEqual(await self.projection.check_due(), 1)
        self.assertEqual(self.sale("stage"), ("finished",))
        self.late(minutes=7 * 60)
        self.assertEqual(await self.projection.check_due(), 1)  # nada mudou desde então, e ninguém volta a ela
        self.assertEqual(self.sale("stage", "due_at"), ("finished", None))

    async def test_an_answer_without_a_change_keeps_the_last_check_of_a_finished_sale(self):
        """A lista do dia não mostra uma troca de itens: só a releitura de 6 horas a percebe (#191)."""
        self.bling.put(sale(status=DONE))
        await self.follow(situacao={"id": int(DONE)})
        (due,) = self.sale("due_at")
        await self.follow("ev-2", situacao={"id": int(DONE)})
        self.assertEqual(self.sale("due_at", "revision"), (due, 1))
        self.late(minutes=6 * 60 + 1)
        self.bling.put(sale(status=DONE, items=(PUMP, SEAL)))
        self.assertEqual(await self.projection.check_due(), 1)
        self.assertEqual(self.sale("revision"), (2,))

    async def test_an_event_of_the_old_connection_does_not_end_the_round(self):
        await self.arrive("velho", 502)
        self.reconnect()
        self.mine = await self.source()
        self.bling.put(sale(501), sale(503))
        for order in (501, 503):
            await self.arrive(f"novo-{order}", order)
            self.late(str(order), minutes=10)
        self.late("502", minutes=60)  # o mais antigo de todos
        await self.projection.check_due()
        self.assertEqual([order for _, order in self.bling.reads], ["501", "503"])
        self.assertEqual({row[1] for row in self.events()}, {"ignored", "done"})

    async def test_an_event_whose_task_was_lost_is_found(self):
        await self.arrive()
        self.query("DELETE FROM fila.procrastinate_jobs")
        self.assertEqual(await self.projection.check_due(), 0)
        self.late()
        self.assertEqual(await self.projection.check_due(), 1)
        self.assertEqual((self.sale("stage"), self.events()[0][1]), (("open",), "done"))

    async def test_a_sale_that_no_event_told_about_is_found_once_in_a_while(self):
        self.bling.days[A] = [ListedSale("501", OPEN, Decimal("150.5")), ListedSale("502", DONE, Decimal(10))]
        self.bling.put(sale(502, status=DONE, total=Decimal(10)))
        await self.follow()
        self.assertEqual(await self.projection.find_missing(), 1)
        self.assertEqual(await self.projection.find_missing(), 0)  # nem procura de novo tão cedo
        self.assertEqual(len(self.bling.listings), 1)
        self.assertEqual(self.sale("stage", "doubt", order="502"), ("unknown", "not_read"))
        self.assertEqual(await self.projection.check_due(), 1)
        self.assertEqual(self.sale("stage", "last_event_at", order="502"), ("finished", None))
        # Uma diferença também manda ler de novo, e nunca é copiada direto da lista.
        self.query("UPDATE pos_companies SET listed_at = NULL")
        self.bling.days[A] = [ListedSale("501", CANCELLED, Decimal("150.5"))]
        self.assertEqual(await self.projection.find_missing(), 1)
        self.assertEqual(self.sale("stage"), ("open",))

    async def test_a_busy_bling_stops_the_round(self):
        for order in (1, 2, 3):
            self.bling.put(sale(order))
            await self.follow(f"ev-{order}", order)
            self.late(str(order))
            self.bling.put(BlingLimited(30), order=str(order))
        before = len(self.bling.reads)
        with self.assertLogs("app.jobs", "WARNING"):
            self.assertEqual(await self.projection.check_due(), 0)
        self.assertEqual(len(self.bling.reads), before + 1)

    async def test_two_workers_do_not_check_the_same_sale(self):
        for order in range(1, 5):
            self.bling.put(sale(order))
            await self.follow(f"ev-{order}", order)
            self.late(str(order))
        before = len(self.bling.reads)
        await asyncio.gather(self.projection.check_due(), self.new_projection().check_due())
        await self.projection.check_due()
        self.assertEqual(sorted(order for _, order in self.bling.reads[before:]), ["1", "2", "3", "4"])

    async def test_a_disconnected_or_closed_company_is_left_alone(self):
        await self.follow()
        self.late()
        self.query("UPDATE bling_connections SET status = 'disconnected', ended_at = now() WHERE company_id = %s", A)
        self.assertEqual((await self.projection.check_due(), await self.projection.find_missing()), (0, 0))
        self.assertEqual(len(self.bling.reads), 1)

    async def test_an_old_sale_leaves_and_a_recent_one_stays(self):
        await self.follow()
        self.bling.put(sale(502))
        await self.follow("ev-2", 502)
        self.query(
            "UPDATE pos_orders SET created_at = now() - interval '91 days', last_event_at = NULL, observed_at = NULL "
            "WHERE order_ref = '501'"
        )
        with self.assertLogs("app.jobs", "INFO") as logs:
            await housekeeping(self.worker)
        self.assertIn("1 vendas", logs.output[0])
        self.assertEqual((self.sale(), self.sale("stage", order="502")), (None, ("open",)))


class ServiceTests(StorageTestCase):
    """O worker consulta pela mesma conexão da página, sem ser uma pessoa."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.worker = self.open(WorkerDatabase)
        self.fake = SalesBling()
        self.waits: list[float] = []

        async def wait(seconds: float) -> None:
            self.waits.append(seconds)

        self.connections = service_connections(self.worker, SETTINGS, settings(KEY))
        self.connections.transport, self.connections.pace = self.fake.transport(), Pace(wait)
        self.sales = BlingSales(self.connections)
        detail = {"id": 501, "numero": 9001, "loja": {"id": 101}, "vendedor": {"id": 7}, "situacao": {"id": 6},
                  "total": 150.5, "contato": {"nome": "Pessoa Fictícia"},
                  "itens": [{"produto": {"id": 31}, "codigo": "BOMBA-1", "descricao": "Bomba de drenagem",
                             "quantidade": 1, "valor": 150.5}]}  # fmt: skip
        self.fake.results["getSalesOrder"] = text_result({"data": detail})

    async def test_reads_a_sale_without_who_bought(self):
        await self.save(value=access(access_token="token-ficticio"))  # noqa: S106
        found = await self.sales.read(Place(A, "bling_mcp", 1), "501")
        self.assertEqual(found, sale())
        self.assertNotIn("Fictícia", repr(found))
        self.assertEqual(self.value("SELECT failure FROM bling_health WHERE company_id = %s", A), None)

    async def test_nothing_is_asked_with_another_generation_or_company(self):
        await self.save(value=access(access_token="token-ficticio"))  # noqa: S106
        with self.assertRaises(ConnectionChanged):
            await self.sales.read(Place(A, "bling_mcp", 7), "501")
        with self.assertRaises(AuthorizationRequired):
            await self.sales.read(Place(B, "bling_mcp", 1), "501")
        self.assertEqual(self.fake.mcp_methods, [])

    async def test_an_expired_access_is_renewed_by_the_service(self):
        await self.save(value=access(access_token="token-ficticio", expires_at=datetime.now(UTC) - timedelta(1)))  # noqa: S106
        self.assertEqual((await self.sales.read(Place(A, "bling_mcp", 1), "501")).order, "501")
        self.assertEqual(len(self.fake.token_requests), 1)

    async def test_the_day_is_listed_in_a_few_pages(self):
        await self.save(value=access(access_token="token-ficticio"))  # noqa: S106
        page = {"data": [{"id": 1, "situacao": {"id": 6}, "total": 10}, {"id": "x"}], "_meta": {"has_more": True}}
        self.fake.pages = [text_result(page)] * 5
        today = datetime.now(UTC).date()
        found = await self.sales.listed(Place(A, "bling_mcp", 1), today, today, 3)
        self.assertEqual((found.sales, found.next), ([ListedSale("1", "6", Decimal(10))] * 2, 5))
        self.assertEqual(len(self.fake.calls), 2)

    async def test_the_service_only_sees_the_company_of_the_moment_and_administers_nothing(self):
        await self.save()
        seen = text("SELECT company_id FROM bling_credentials")
        async with self.worker.transaction() as session:
            self.assertEqual((await session.execute(seen)).all(), [])
        for company, expected in ((A, [(A,)]), (B, [])):
            async with service_transaction(self.worker, Identity(SERVICE, company)) as session:
                self.assertEqual((await session.execute(seen)).all(), expected)
                self.assertEqual(await session.scalar(text("SELECT actor_role()")), "service")
                self.assertFalse(
                    await session.scalar(text("SELECT coalesce(actor_company() <> :a, true)"), {"a": company})
                )
        self.query("UPDATE companies SET deactivated_at = now() WHERE id = %s", A)
        async with service_transaction(self.worker, Identity(SERVICE, A)) as session:
            self.assertIsNone(await session.scalar(text("SELECT actor_role()")))

    async def test_the_api_cannot_pretend_to_be_the_service(self):
        async with service_transaction(self.open(ApiDatabase), Identity(SERVICE, A)) as session:
            self.assertIsNone(await session.scalar(text("SELECT actor_role()")))
            self.assertEqual((await session.execute(text("SELECT id FROM units"))).all(), [])


if __name__ == "__main__":
    unittest.main()
