"""A atualização da Central: uma tela que só recebe mudanças precisa terminar igual a uma aberta agora."""

import asyncio
import random
import unittest
from dataclasses import replace

from access_support import BRUNO, HUGO
from pos_support import message
from sale_support import CANCELLED, DONE, OPEN, IntakeTestCase, sale
from session_support import ANA, FABIO, SETTINGS, A
from test_links import DEPOSITO, NORTE

from app.access.sessions import close_session
from app.pos.operations import Cursor

UPDATES = "/operacoes/atualizacoes"


class Screen:
    """O que a página faz com cada resposta (app/static/operations.js), em Python."""

    def __init__(self, tab) -> None:
        self.tab, self.sales, self.cursor = tab, {}, None
        self.full = self.sizes = 0

    async def poll(self) -> dict:
        path = f"{UPDATES}?desde={self.cursor}" if self.cursor else UPDATES
        answer = await self.tab.get(path)
        answer.raise_for_status()
        view = answer.json()
        self.sizes += len(answer.content)
        if view["completa"]:
            self.full += 1
            self.sales = {}
        self.sales |= {one["id"]: one for one in view["vendas"]}
        self.cursor = view["cursor"]
        if view["visiveis"] is not None:
            if set(view["visiveis"]) - set(self.sales):
                self.cursor = None  # falta uma venda que não mudou: só uma lista inteira a traz
                return await self.poll()
            self.sales = {one: self.sales[one] for one in view["visiveis"]}
        return view


class UpdatesTestCase(IntakeTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.publish_rules()
        await self.store()
        await self.store("102", NORTE)
        await self.person()
        await self.person(BRUNO, "8")

    async def screen(self, person=ANA, company=A) -> Screen:
        return Screen(await self.tab(person, company))

    async def move(self, order: int, name: str, **changes) -> None:
        """A venda muda no Bling, o aviso chega e o worker a lê."""
        now = self.bling.answers.get((A, str(order)), sale(order, number=str(order)))
        self.bling.put(replace(now, **changes))
        now = self.bling.answers[A, str(order)]
        said = {
            "loja": {"id": int(now.store)},
            "vendedor": {"id": int(now.seller)},
            "situacao": {"id": int(now.status)},
        }
        await self.follow(name, order, total=float(now.total), **said)

    async def same(self, *screens: Screen) -> None:
        for one in screens:
            await one.poll()
            whole = (await one.tab.get("/operacoes")).json()["vendas"]
            self.assertEqual(one.sales, {sale["id"]: sale for sale in whole})

    async def numbers(self, screen: Screen) -> list[str]:
        await screen.poll()
        return sorted(one["numero"] for one in screen.sales.values())


class DeltaTests(UpdatesTestCase):
    async def test_only_what_changed_comes_again(self):
        screen = await self.screen()
        await self.move(1, "a")
        await self.move(2, "b")
        first = await screen.poll()
        self.assertEqual((first["completa"], len(first["vendas"])), (True, 2))
        quiet = await screen.poll()
        self.assertEqual((quiet["completa"], quiet["vendas"], quiet["visiveis"]), (False, [], None))
        await self.move(1, "c", status=DONE)
        changed = await screen.poll()
        self.assertEqual([(one["numero"], one["etapa"]) for one in changed["vendas"]], [("1", "finalizada")])
        self.assertEqual(changed["visiveis"], None)
        await self.move(3, "d")
        self.assertEqual(len((await screen.poll())["visiveis"]), 3)
        await self.same(screen)
        self.assertEqual(screen.full, 1)

    async def test_an_event_waiting_for_an_answer_already_moves_the_screen(self):
        await self.move(1, "a")
        screen = await self.screen()
        await screen.poll()
        self.assertEqual(await self.send(message(1, "b")), 204)
        event = self.event("b")
        self.bling.gates[len(self.bling.reads) + 1] = gate = asyncio.Event()
        reading = asyncio.create_task(self.projection.follow(event))
        await self.bling.reached(2)
        waiting = (await screen.poll())["vendas"]
        self.assertEqual([(one["numero"], one["esperando_desde"] is not None) for one in waiting], [("1", True)])
        gate.set()
        await reading
        self.assertIsNone((await screen.poll())["vendas"][0]["esperando_desde"])

    async def test_a_sale_that_changes_hands_leaves_one_screen_and_enters_the_other(self):
        fabio, bruno, ana = [await self.screen(person) for person in (FABIO, BRUNO, ANA)]
        await self.move(1, "a")
        self.assertEqual([await self.numbers(one) for one in (fabio, bruno, ana)], [["1"], [], ["1"]])
        await self.move(1, "b", store="102", seller="8")
        self.assertEqual([await self.numbers(one) for one in (fabio, bruno, ana)], [[], ["1"], ["1"]])
        await self.move(1, "c", store="101", seller="7")
        self.assertEqual([await self.numbers(one) for one in (fabio, bruno, ana)], [["1"], [], ["1"]])
        self.assertEqual(fabio.full, 1)  # sair e voltar é só uma mudança: nada foi pedido de novo por inteiro

    async def test_a_sale_too_old_leaves_and_a_deleted_one_stays_as_deleted(self):
        await self.move(1, "a", status=DONE)
        await self.move(2, "b")
        screen = await self.screen()
        await screen.poll()
        self.query(
            "UPDATE pos_orders SET (last_event_at, changed_at, created_at) = (SELECT m, m, m FROM ("
            "SELECT now() - interval '25 hours' AS m) old) WHERE order_ref = '1'"
        )
        await self.follow("c", 2, "order.deleted")
        self.assertEqual(await self.numbers(screen), ["2"])
        self.assertEqual([one["etapa"] for one in screen.sales.values()], ["excluida"])
        await self.same(screen)

    async def test_many_changes_in_any_order_end_in_the_same_screen(self):
        """Telas com alcances diferentes, perguntando em momentos quaisquer, enquanto dois workers gravam."""
        chance = random.Random(83)  # noqa: S311 (só varia o teste, sempre do mesmo jeito)
        screens = [await self.screen(person) for person in (ANA, HUGO, BRUNO, FABIO)]
        for turn in range(12):
            moves = [
                self.move(
                    order,
                    f"{turn}-{order}",
                    status=chance.choice((OPEN, DONE, CANCELLED)),
                    store=chance.choice(("101", "102")),
                    seller=chance.choice(("7", "8")),
                )
                for order in chance.sample(range(1, 9), 2)
            ]
            await asyncio.gather(*moves, *(one.poll() for one in chance.sample(screens, 2)))
        await self.same(*screens)
        self.assertEqual({one.full for one in screens[:2]}, {1})


class ScopeTests(UpdatesTestCase):
    async def test_a_cursor_that_no_longer_fits_brings_everything_again(self):
        await self.move(1, "a")
        screen = await self.screen()
        await screen.poll()
        good = Cursor.read(screen.cursor)
        for bad in ("x", "1.2.3", str(replace(good, version=10**9)), str(replace(good, scope="0" * 64))):
            screen.cursor = bad
            self.assertTrue((await screen.poll())["completa"], bad)
        self.assertEqual((await screen.tab.get(f"{UPDATES}?desde={'a' * 121}")).status_code, 422)

    async def test_the_cursor_of_one_person_gives_nothing_to_another(self):
        await self.move(1, "a", seller="8")
        ana, fabio = await self.screen(), await self.screen(FABIO)
        await ana.poll()
        fabio.cursor = ana.cursor
        view = await fabio.poll()
        self.assertEqual((view["completa"], view["vendas"], view["visiveis"]), (True, [], None))

    async def test_losing_the_link_the_unit_name_or_the_connection_starts_over(self):
        await self.move(1, "a")
        fabio, ana = await self.screen(FABIO), await self.screen()
        for one in (fabio, ana):
            self.assertEqual(await self.numbers(one), ["1"])
        self.query("UPDATE units SET name = 'Balcão' WHERE id = %s", DEPOSITO)
        self.assertEqual({one["unidade"]["nome"] for one in (await ana.poll())["vendas"]}, {"Balcão"})
        self.query("UPDATE bling_person_links SET ended_at = now(), end_reason = 'removed' WHERE external_id = '7'")
        self.assertEqual(await self.numbers(fabio), [])
        self.assertEqual((await ana.poll())["vendas"][0]["vendedor"]["estado"], "nao_ligado")
        self.reconnect()
        self.assertEqual(await self.numbers(ana), [])

    async def test_a_closed_session_or_a_lost_access_stops_the_updates(self):
        await self.move(1, "a")
        fabio, ana = await self.screen(FABIO), await self.screen()
        for one in (fabio, ana):
            await one.poll()
        await close_session(self.database, SETTINGS, ana.tab.code)
        self.query(
            "UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s AND company_id = %s", FABIO, A
        )
        for one in (fabio, ana):
            answer = await one.tab.get(f"{UPDATES}?desde={one.cursor}")
            self.assertEqual(answer.status_code, 401)
            self.assertNotIn("vendas", answer.text)

    async def test_asking_alone_does_not_keep_the_session_open(self):
        screen = await self.screen()
        self.age(screen.tab.code, idle=10)
        seen = self.value("SELECT max(last_activity_at) FROM sessions")
        await screen.poll()
        self.assertEqual(self.value("SELECT max(last_activity_at) FROM sessions"), seen)
        await screen.tab.get("/operacoes")
        self.assertGreater(self.value("SELECT max(last_activity_at) FROM sessions"), seen)


class LoadTests(UpdatesTestCase):
    async def test_many_tabs_and_an_old_history_cost_neither_the_bling_nor_a_full_read(self):
        """Noventa dias de vendas, quarenta abas e uma fila que chega de uma vez."""
        self.query(
            "INSERT INTO pos_orders (company_id, connector, generation, order_ref, version, created_at, stage,"
            " store_ref, seller_ref, observed_at, changed_at) SELECT %s, 'bling_mcp', 1, 'old-' || n, 0, moment,"
            " 'finished', '101', '7', moment, moment FROM"
            " (SELECT n, now() - n * interval '6 minutes' - interval '3 days' AS moment"
            " FROM generate_series(1, 20000) n) g",
            A,
        )
        self.query("ANALYZE pos_orders")
        await asyncio.gather(*(self.move(order, f"a-{order}") for order in range(1, 41)))
        tabs = [await self.tab(person) for person in (ANA, HUGO, BRUNO, FABIO)]
        screens = [Screen(tab) for tab in tabs * 10]
        await asyncio.gather(*(one.poll() for one in screens))
        reads = len(self.bling.reads)
        for _ in range(3):
            await asyncio.gather(*(one.poll() for one in screens))
        self.assertEqual(len(self.bling.reads), reads)
        self.assertEqual({one.full for one in screens}, {1})
        self.assertEqual([len(one.sales) for one in screens[:4]], [40, 40, 0, 40])
        plan = self.query(
            "EXPLAIN SELECT id FROM pos_orders WHERE company_id = %s"
            " AND now() - interval '2 days' < GREATEST(last_event_at, changed_at, created_at)",
            A,
        )
        self.assertIn("ix_pos_orders_moved", str(plan))


if __name__ == "__main__":
    unittest.main()
