"""O que a auditoria pediu para provar sobre os avisos de venda: identidade, travas, espera e cobertura (D8 e D9-01).

As corridas são montadas com conexões independentes e barreiras: nenhum resultado depende da velocidade da máquina.
"""

import asyncio
import unittest
from decimal import Decimal

import psycopg
from pos_support import message
from sale_support import DONE, PUMP, SEAL, sale
from session_support import A
from test_pos_projection import ProjectionTestCase

from app.config import AdminDatabase
from app.integrations.resilience import BlingLimited
from app.pos.projection import ListedSale


class IdentityTests(ProjectionTestCase):
    """D8-01: o identificador do aviso é da conta que o enviou. Nada garante que duas contas não usem o mesmo."""

    async def test_the_same_event_id_of_another_account_is_another_event(self):
        await self.follow("igual")
        self.reconnect()
        self.mine = await self.source()
        self.bling.put(sale(status=DONE))
        await self.follow("igual", situacao={"id": 9})
        self.assertEqual(self.sale("stage", generation=2), ("finished",))
        self.assertEqual(self.sale("stage"), ("open",))
        kept = self.query("SELECT generation, state FROM bling_events WHERE event_id = 'igual' ORDER BY generation")
        self.assertEqual(kept, [(1, "done"), (2, "done")])

    async def test_inside_one_connection_a_replay_still_counts_once(self):
        await self.follow("igual")
        self.assertEqual(await self.send(message(501, "igual")), 204)
        self.assertEqual((len(self.events()), self.jobs()), (1, 1))

    async def test_the_same_account_connected_again_reads_again_and_only_once(self):
        """O que a conexão anterior deixou por ler foi descartado com ela: ignorar o reenvio perderia a venda."""
        self.query("UPDATE bling_connections SET account_id = 'provada' WHERE company_id = %s", A)
        self.mine = await self.source()
        self.assertEqual(await self.send(message(501, "igual")), 204)
        self.reconnect("provada")
        for _ in range(2):
            self.assertEqual(await self.send(message(501, "igual")), 204)
        for event in [row[0] for row in self.query("SELECT id FROM bling_events ORDER BY id")]:
            await self.projection.follow(event)
        self.assertEqual([row[1:3] for row in self.events()], [("ignored", "old_connection"), ("done", "applied")])


class LockTests(ProjectionTestCase):
    """D8-02: quem começa uma leitura e quem a termina travam na mesma ordem: conexão, venda e avisos."""

    async def test_starting_and_finishing_together_never_wait_for_each_other(self):
        first, second = await self.arrive("ev-1"), await self.arrive("ev-2")
        claim = self.query("SELECT sale, claim, events FROM claim_pos_order(%s)", first)[0]
        self.assertEqual(set(claim[2]), {first, second})
        with psycopg.connect(**self.settings(AdminDatabase).connection("termina")) as finishing:
            finishing.execute("SET deadlock_timeout = '200ms'")
            finishing.execute("SET lock_timeout = '5s'")
            finishing.execute("SELECT FROM pos_orders WHERE id = %s FOR UPDATE", (claim[0],))
            starting = asyncio.create_task(
                asyncio.to_thread(self.query, "SELECT step FROM claim_pos_order(%s)", second)
            )
            await self.blocked()
            done = "SELECT settle_pos_order(%s, %s, %s, true, NULL, NULL)"
            finished = await asyncio.to_thread(lambda: finishing.execute(done, claim).fetchone())
            finishing.commit()
        self.assertEqual((finished, await starting), (("applied",), [("finished",)]))
        self.assertEqual([row[1] for row in self.events()], ["done", "done"])

    async def test_an_event_that_arrives_while_a_read_ends_waits_its_turn(self):
        first = await self.arrive("ev-1")
        claim = self.query("SELECT sale, claim, events FROM claim_pos_order(%s)", first)[0]
        self.query("UPDATE pos_orders SET waiting_since = NULL")  # como se a leitura anterior já tivesse terminado
        with psycopg.connect(**self.settings(AdminDatabase).connection("termina")) as finishing:
            finishing.execute("SET deadlock_timeout = '200ms'")
            finishing.execute("SELECT FROM pos_orders WHERE id = %s FOR UPDATE", (claim[0],))
            arriving = asyncio.create_task(self.arrive("ev-2"))
            await self.blocked()
            # O contador da empresa vem sempre depois da venda: quem espera por ela ainda não o tem.
            await asyncio.to_thread(finishing.execute, "SELECT next_pos_version(%s)", (A,))
            finishing.commit()
        second = await arriving
        arrived = self.value("SELECT received_at FROM bling_events WHERE id = %s", second)
        self.assertGreaterEqual(self.sale("waiting_since")[0], arrived)

    async def test_two_events_of_a_sale_not_kept_yet_never_wait_for_each_other(self):
        """Sem a linha da venda, cada leitura travava o próprio aviso e depois queria o da outra (#191)."""
        for number, kinds in enumerate((("order.updated", "order.deleted"), ("order.updated", "order.updated")), 600):
            with self.subTest(kinds=kinds):
                events = [await self.arrive(f"{number}-{one}", number, kind) for one, kind in enumerate(kinds)]
                with psycopg.connect(**self.settings(AdminDatabase).connection("nascendo")) as first:
                    # Outra transação está criando a mesma venda, e desiste: as duas leituras já esperam por ela.
                    first.execute(
                        "INSERT INTO pos_orders (company_id, connector, generation, order_ref, created_at) "
                        "VALUES (%s, 'bling_mcp', 1, %s, now())", (A, str(number))
                    )  # fmt: skip
                    claim = "SELECT step FROM claim_pos_order(%s)"
                    reading = [asyncio.create_task(asyncio.to_thread(self.query, claim, one)) for one in events]
                    await self.blocked(2)
                    first.rollback()
                steps = sorted(found[0][0] for found in await asyncio.gather(*reading))
                self.assertEqual(steps, ["finished"] * 2 if "order.deleted" in kinds else ["read"] * 2)

    async def blocked(self, count: int = 1) -> None:
        waiting = (
            "SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a USING (pid) WHERE NOT l.granted AND a.datname = %s"
        )
        async with asyncio.timeout(20):
            while self.value(waiting, self.name) < count:  # noqa: ASYNC110 (o limite acima evita travar)
                await asyncio.sleep(0.02)


class WaitingTests(ProjectionTestCase):
    """D9-01: um aviso aceito e ainda não lido já torna antigo o que se sabe da venda."""

    async def test_it_waits_from_the_moment_the_event_is_accepted(self):
        await self.follow("ev-1")
        self.assertEqual(self.sale("waiting_since"), (None,))
        before = self.sale("version")[0]
        await self.arrive("ev-2")
        self.assertIsNotNone(self.sale("waiting_since")[0])
        self.assertGreater(self.sale("version")[0], before)  # quem está com a tela aberta também fica sabendo

    async def test_an_answer_does_not_erase_the_wait_of_a_newer_event(self):
        gate = self.bling.gates[1] = asyncio.Event()
        reading = asyncio.create_task(self.follow("ev-1"))
        await self.bling.reached()
        newer = await self.arrive("ev-2")
        gate.set()
        await reading
        arrived = self.value("SELECT received_at FROM bling_events WHERE id = %s", newer)
        self.assertEqual(self.sale("stage", "waiting_since"), ("open", arrived))
        await self.projection.follow(newer)
        self.assertEqual(self.sale("waiting_since"), (None,))


class CoverageTests(ProjectionTestCase):
    """D8-03: procurar só nas primeiras páginas deixava vendas de fora sem que ninguém soubesse."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.bling.days[A] = [ListedSale(str(number), DONE, Decimal(10)) for number in range(1, 8)]
        self.bling.paged = 2

    def coverage(self) -> tuple:
        return self.query("SELECT listing_page, covered_at IS NOT NULL, covered_whole FROM pos_companies")[0]

    def wait(self, seconds: int) -> None:
        self.query("UPDATE pos_companies SET listed_at = listed_at - make_interval(secs => %s)", seconds)

    async def test_it_goes_on_from_where_it_stopped_until_the_last_page(self):
        found = []
        for _ in range(4):
            # Outro worker a cada vez: o que se sabe da varredura está no banco.
            found.append(await self.new_projection().find_missing())
            self.wait(60)
        self.assertEqual((found, self.bling.pages), ([2, 2, 2, 1], [1, 2, 3, 4]))
        self.assertEqual(self.coverage(), (1, True, True))
        self.assertEqual(await self.projection.find_missing(), 0)  # terminou: só de novo no intervalo grande
        self.assertEqual(len(self.bling.pages), 4)

    async def test_a_failure_does_not_move_it_and_a_reconnection_starts_over(self):
        await self.projection.find_missing()
        self.wait(60)
        days, self.bling.days[A] = self.bling.days[A], BlingLimited(30)
        with self.assertRaises(BlingLimited):  # quem chama registra e tenta na volta seguinte
            await self.projection.find_missing()
        self.assertEqual(self.coverage(), (2, False, None))
        self.reconnect()
        self.mine = await self.source()
        self.bling.days[A] = days
        self.wait(700)
        await self.projection.find_missing()
        self.assertEqual(self.bling.pages, [1, 1])

    async def test_a_late_answer_does_not_undo_the_progress_of_another(self):
        first = self.query("SELECT company, connector, generation, claim FROM claim_pos_listing(600, 50)")[0]
        self.wait(700)
        await self.projection.find_missing()
        late = "SELECT note_listed_pos_orders(%s, %s, %s, %s, 9, true, '[]'::jsonb)"
        self.assertEqual(self.value(late, *first), 0)
        self.assertEqual(self.coverage()[0], 2)

    async def test_a_finished_sale_that_changed_is_read_once_more(self):
        """A lista do dia não traz os itens: uma troca deles depois do fim só aparece em uma leitura inteira."""
        self.bling.put(sale(status=DONE))
        await self.follow(situacao={"id": 9})
        self.assertIsNotNone(self.sale("due_at")[0])
        self.bling.put(sale(status=DONE, items=(PUMP, SEAL)))
        self.late(minutes=7 * 60)
        self.assertEqual(await self.projection.check_due(), 1)
        self.assertEqual(len(self.sale("items")[0]), 2)


if __name__ == "__main__":
    unittest.main()
