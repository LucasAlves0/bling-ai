"""Uma venda vira no máximo uma sugestão, para uma pessoa, e o motivo de cada decisão fica guardado."""

import asyncio
import unittest
from dataclasses import replace
from decimal import Decimal
from unittest.mock import patch

from access_support import BRUNO, DAVI, HUGO, identity
from offer_support import RETENTOR, SEATED, FakeStock, OfferTestCase
from pos_support import message
from sale_support import DONE, PUMP, SEAL, sale
from session_support import ANA, FABIO, A, B
from sqlalchemy import text
from test_links import DEPOSITO, NORTE, SUL

from app.access import links
from app.access.context import company_transaction
from app.access.links import PlaceKind
from app.access.permissions import AccessDenied
from app.offers import rules
from app.offers.engine import Reason
from app.offers.evaluation import OfferEvaluator, Outcome
from app.offers.metrics import STEPS
from app.offers.settings import Mode
from app.pos.projection import Projection


class DecisionTests(OfferTestCase):
    async def test_in_silence_everything_is_decided_and_nobody_sees_it(self):
        _, _, computer = await self.prepare()
        await self.follow()
        self.assertEqual(self.outcomes(), [Outcome.SILENT])
        self.assertEqual(self.offers(), [(*SEATED, computer, "shadow")])
        [(place, products, deposits)] = self.stock.asked
        self.assertEqual((place.company, place.generation, products, deposits), (A, 1, ("32",), ("10",)))
        for person, seen in ((ANA, 1), (HUGO, 1), (BRUNO, 0), (FABIO, 0)):
            async with company_transaction(self.database, identity(person)) as operation:
                found = await operation.session.scalar(text("SELECT count(*) FROM offers"))
                decisions = await operation.session.scalar(text("SELECT count(*) FROM offer_decisions"))
            self.assertEqual((found, decisions), (seen, seen), person)

    async def test_off_by_default_and_nothing_from_before_is_judged(self):
        await self.prepare(Mode.OFF)
        await self.follow("ev-1")
        self.assertEqual(self.outcomes(), [])
        # O aviso chegou antes de ligar, e a leitura terminou depois.
        self.assertEqual(await self.send(message(event_id="ev-2")), 204)
        await self.turn(Mode.SHADOW)
        await self.projection.follow(self.event("ev-2"))
        self.assertEqual((self.outcomes(), self.offers()), ([], []))
        await self.follow("ev-3")
        self.assertEqual(self.outcomes(), [Outcome.SILENT])

    async def test_checking_a_sale_never_suggests(self):
        await self.prepare(Mode.OFF)
        self.bling.put(sale(501, items=(SEAL,), total=Decimal("150.5")))
        await self.follow()
        await self.turn(Mode.SHADOW)
        self.bling.put(sale(501))  # agora serviria
        self.query("UPDATE pos_orders SET due_at = now()")
        self.assertEqual(await self.projection.check_due(), 1)
        self.assertEqual(await self.projection.find_missing(), 0)
        self.assertEqual(await self.evaluator.catch_up(), 0)
        self.assertEqual((self.outcomes(), self.stock.asked), ([], []))

    async def test_each_missing_piece_has_its_reason_and_asks_nothing(self):
        await self.prepare()
        cases = {
            Reason.NOT_OPEN: {"status": DONE},
            Reason.INCOMPLETE: {"items": (PUMP, replace(SEAL, product=None))},
            Outcome.NO_RULE: {"items": (SEAL,)},
            "unknown_store": {"store": "999"},
            "unknown_person": {"seller": "999"},
        }
        for number, (outcome, changes) in enumerate(cases.items(), 601):
            with self.subTest(outcome=outcome):
                self.bling.put(sale(number, **changes))
                # O aviso não informa a situação nem os códigos: só a leitura diz.
                silent = dict.fromkeys(("loja", "vendedor", "situacao", "total"))
                await self.follow(f"ev-{number}", number, **silent)
                self.assertEqual(self.outcomes()[-1], outcome)
        self.assertEqual((self.stock.asked, self.offers()), ([], []))
        # O motivo de cada regra é contado, sem dizer nada da venda.
        [(refusals,)] = self.query("SELECT refusals FROM offer_decisions WHERE outcome = 'nenhuma_regra'")
        self.assertEqual(refusals, {Reason.WITHOUT_X: 1})

    async def test_stock_has_to_be_known_and_enough(self):
        await self.prepare()
        for number, (amount, reason) in enumerate(
            ((None, "UNKNOWN"), (Decimal(0), "SHORT"), (Decimal(-2), "SHORT")), 701
        ):
            self.stock.amounts = {"32": amount}
            self.bling.put(sale(number))
            await self.follow(f"ev-{number}", number)
            [(outcome, refusals, calls)] = self.query(
                "SELECT outcome, refusals, stock_calls FROM offer_decisions ORDER BY id DESC LIMIT 1"
            )
            self.assertEqual((outcome, refusals, calls), (Outcome.NO_RULE, {Reason[f"STOCK_{reason}"]: 1}, 1))
        # Sem um depósito ligado à unidade, nem pergunta.
        await links.unlink_place(self.database, identity(ANA), PlaceKind.DEPOSIT, self.deposit)
        self.bling.put(sale(704))
        await self.follow("ev-704", 704)
        self.assertEqual((self.outcomes()[-1], len(self.stock.asked)), (Outcome.NO_RULE, 3))
        self.assertEqual(self.offers(), [])

    async def test_the_best_rule_that_has_stock_and_one_question_for_all(self):
        await self.prepare()
        await self.publish_rule(offer=replace(RETENTOR, id="40"), priority=1, title="Sem estoque")
        await self.publish_rule(offer=replace(RETENTOR, id="41"), priority=2, unit=NORTE, title="Outra unidade")
        chosen = await self.publish_rule(offer=replace(RETENTOR, id="42"), priority=3, unit=DEPOSITO, title="Esta")
        self.stock.amounts = {"32": Decimal(9), "40": Decimal(0), "41": Decimal(9), "42": Decimal(9)}
        await self.follow()
        self.assertEqual([asked[1] for asked in self.stock.asked], [("32", "40", "42")])
        winner = "SELECT v.rule_id FROM offers o JOIN offer_rule_versions v ON v.id = o.version_id"
        self.assertEqual(self.value(winner), chosen)

    async def test_two_companies_with_the_same_codes_do_not_mix(self):
        await self.prepare()
        await self.store(place=SUL, actor=DAVI, company=B)
        await self.store(external="10", place=SUL, actor=DAVI, company=B, kind=PlaceKind.DEPOSIT)
        await self.person(FABIO, actor=DAVI, company=B)
        theirs = await self.source(DAVI, B, "conta-b", "segredo-ficticio-da-outra-conta")
        self.publish_rules(B, DAVI)
        self.bling.put(sale(501), company=B)
        await self.turn(Mode.SHADOW, DAVI, B)
        await self.follow()
        await self.follow("ev-b", source=theirs, secret="segredo-ficticio-da-outra-conta", account="conta-b")
        self.assertEqual((self.outcomes(), self.outcomes(B)), ([Outcome.SILENT], [Outcome.NO_RULE]))
        self.assertEqual((len(self.offers()), self.offers(B)), (1, []))


class OnceTests(OfferTestCase):
    async def test_one_suggestion_for_a_sale_whatever_happens_later(self):
        await self.prepare()
        await self.follow("ev-1")
        self.bling.put(sale(501, items=(PUMP, replace(PUMP, product="33"))))
        await self.follow("ev-2")
        await self.projection.follow(self.event("ev-2"))
        self.assertEqual(self.outcomes(), [Outcome.SILENT, Outcome.ALREADY])
        self.assertEqual((len(self.offers()), len(self.stock.asked)), (1, 1))

    async def test_many_workers_at_once_leave_one(self):
        await self.prepare()
        self.projection = Projection(self.projection._database, self.bling)  # guarda, e ninguém decide ainda
        await self.follow()
        self.assertEqual(self.outcomes(), [None])
        workers = [self.new_evaluator() for _ in range(4)]
        self.assertEqual(sum(await asyncio.gather(*(worker.catch_up() for worker in workers))), 1)
        self.assertEqual((self.outcomes(), len(self.offers()), len(self.stock.asked)), ([Outcome.SILENT], 1, 1))

    async def test_a_worker_that_took_too_long_does_not_write_over_the_next(self):
        await self.prepare()
        other = self.new_evaluator(stock=FakeStock())

        async def meanwhile():
            self.stock.before = None
            self.age_decisions(minutes=2)
            self.assertTrue(await other.judge())

        self.stock.before = meanwhile
        await self.follow()
        self.assertEqual((self.outcomes(), len(self.offers())), ([Outcome.SILENT], 1))
        self.assertEqual(self.value("SELECT attempts FROM offer_decisions"), 2)

    async def test_what_changes_while_the_bling_answers_wins(self):
        session, _, _ = await self.prepare()
        person = "SELECT id FROM bling_person_links WHERE ended_at IS NULL"

        async def pause():
            await rules.pause(self.database, identity(ANA), self.rule, 2, True)

        async def another_event():
            self.assertEqual(await self.send(message(number, "ev-novo")), 204)
            await self.projection._claim("claim_pos_order(:event)", event=self.event("ev-novo"))

        async def unlink():
            await links.unlink_person(self.database, identity(ANA), self.value(person))

        async def leave():
            self.query("UPDATE computers SET ended_at = now(), end_reason = 'removed' WHERE ended_at IS NULL")

        async def turn_off():
            await self.turn(Mode.OFF)

        async def connect_again():
            self.reconnect()

        steps = {
            "regra_mudou": (pause, lambda: rules.pause(self.database, identity(ANA), self.rule, 3, False)),
            "venda_mudou": (another_event, None),
            "unknown_person": (unlink, self.person),
            "no_computer": (leave, self.computer),
            "desligada": (turn_off, lambda: self.turn(Mode.SHADOW)),
            "old_connection": (connect_again, None),
        }
        for number, (outcome, (change, back)) in enumerate(steps.items(), 801):
            with self.subTest(outcome=outcome):
                self.bling.put(sale(number))
                self.stock.before = change
                await self.follow(f"ev-{number}", number)
                found = "SELECT d.outcome FROM offer_decisions d JOIN pos_orders o ON o.id = d.sale_id "
                self.assertEqual(
                    self.value(found + "WHERE o.order_ref = %s ORDER BY d.id LIMIT 1", str(number)), outcome
                )
                self.stock.before = None
                if back is not None:
                    await back()
        self.assertEqual(self.offers(), [])


class FailureTests(OfferTestCase):
    async def test_a_failure_never_stops_the_sale_and_is_tried_again(self):
        await self.prepare()
        self.stock.fail = TimeoutError()
        with self.assertLogs("app.jobs", "WARNING") as logs:
            await self.follow()
        self.assertEqual(self.events(), [("ev-1", "done", "applied", 1)])
        self.assertEqual((self.projection_stage(), self.outcomes()), ("open", [None]))
        self.assertNotIn("501", str(logs.output))
        self.assertEqual(await self.evaluator.catch_up(), 0)  # ainda não: outro pode estar nela
        self.age_decisions(minutes=2)
        self.stock.fail = None
        self.assertEqual(await self.evaluator.catch_up(), 1)
        self.assertEqual((self.outcomes(), len(self.offers())), ([Outcome.SILENT], 1))

    def projection_stage(self) -> str:
        return self.value("SELECT stage FROM pos_orders")

    async def test_gives_up_after_three_tries_or_when_it_is_late(self):
        await self.prepare()
        self.stock.fail = TimeoutError()
        with self.assertLogs("app.jobs", "WARNING"):
            await self.follow()
            for _ in range(2):
                self.age_decisions(minutes=2)
                await self.evaluator.judge()
        self.age_decisions(minutes=2)
        self.assertEqual(await self.evaluator.catch_up(), 0)
        self.bling.put(sale(502))
        with self.assertLogs("app.jobs", "WARNING"):
            await self.follow("ev-2", 502)
        self.age_decisions(minutes=2)
        self.query("UPDATE offer_decisions SET event_at = now() - interval '6 minutes'")
        self.stock.fail = None
        self.assertEqual(await self.evaluator.catch_up(), 0)
        self.assertEqual((self.outcomes(), self.offers()), (["falha_na_consulta", "atrasada"], []))

    async def test_an_old_event_that_arrives_now_is_late(self):
        await self.prepare()
        self.assertEqual(await self.send(message(ago=600)), 204)
        await self.projection.follow(self.event("ev-1"))
        self.assertEqual((self.outcomes(), self.stock.asked), (["atrasada"], []))

    async def test_without_a_proven_stock_source_it_says_so(self):
        await self.prepare()
        self.projection = Projection(self.projection._database, self.bling, self.new_evaluator(stock=None).judge)
        await self.follow()
        self.assertEqual((self.outcomes(), self.offers()), ([Outcome.NO_SOURCE], []))


class ModeTests(OfferTestCase):
    async def test_nobody_is_warned_without_the_switch_of_the_server(self):
        await self.prepare(Mode.LIVE)
        await self.follow()
        self.assertEqual((self.outcomes(), self.offers()), (["avisos_desligados"], []))
        self.projection = Projection(self.projection._database, self.bling, self.new_evaluator(live=True).judge)
        self.bling.put(sale(502))
        await self.follow("ev-2", 502)
        self.assertEqual((self.outcomes()[-1], self.offers()[0][-1]), (Outcome.OFFERED, "live"))
        async with company_transaction(self.database, identity(FABIO)) as operation:
            self.assertEqual(await operation.session.scalar(text("SELECT count(*) FROM offers")), 1)

    async def test_only_the_owner_turns_it_on_and_only_in_silence_here(self):
        owner = await self.tab()
        path = "/sugestoes/modo"
        view = (await owner.get(path)).json()
        self.assertEqual(view, {"modo": "off", "desde": None, "avisos_liberados": False})
        self.assertEqual((await owner.post(path, modo="live")).status_code, 422)
        self.assertEqual((await owner.post(path, modo="shadow")).status_code, 200)
        before = (await owner.get(path)).json()
        self.assertEqual(before["modo"], "shadow")
        await owner.post(path, modo="shadow")  # repetir não muda a data
        self.assertEqual((await owner.get(path)).json(), before)
        self.assertEqual(self.trail_of()[-1], ("offer_settings.changed", "succeeded"))
        self.query(
            "UPDATE company_memberships SET can_curate = true "
            "WHERE company_id = %s AND role <> 'owner' AND deactivated_at IS NULL",
            A,
        )
        for person in (HUGO, BRUNO, FABIO):
            tab = await self.tab(person)
            self.assertEqual((await tab.get(path)).status_code, 200)
            self.assertEqual((await tab.post(path, modo="off")).status_code, 403)
            with self.assertRaises(AccessDenied), self.assertLogs("app.access", "WARNING"):
                await self.turn(Mode.OFF, person)
        self.assertEqual((await owner.get(path)).json(), before)

    async def test_the_numbers_say_what_happened_and_nothing_else(self):
        await self.prepare(Mode.SHADOW)
        owner = await self.tab()
        path = "/sugestoes/avaliacao"
        self.assertEqual((await owner.get(path)).json()["avaliadas"], 0)
        await self.follow()
        await self.new_evaluator().catch_up()
        view = (await owner.get(path)).json()
        self.assertEqual((view["dias"], view["avaliadas"], view["esperando"], view["incompleta"]), (7, 1, 0, False))
        self.assertEqual((view["resultados"], view["consultas_de_estoque"]), ({"em_silencio": 1}, 1))
        self.assertEqual({step: one["medidas"] for step, one in view["tempos"].items()}, dict.fromkeys(STEPS, 1))
        for one in view["tempos"].values():
            self.assertGreaterEqual(one["maximo"], 0)
            self.assertEqual((one["p95"], one["p99"]), (None, None))  # uma medida não faz um percentil
        self.query("UPDATE offer_decisions SET created_at = created_at - interval '2 days'")
        self.assertEqual((await owner.get(f"{path}?dias=1")).json()["avaliadas"], 0)
        with patch("app.offers.metrics.LIMIT", 1):
            self.assertTrue((await owner.get(path)).json()["incompleta"])
        self.assertEqual((await owner.get(f"{path}?dias=31")).status_code, 422)
        self.assertEqual((await (await self.tab(HUGO)).get(path)).status_code, 200)
        self.assertEqual((await (await self.tab(DAVI, B)).get(path)).json()["avaliadas"], 0)
        for person in (BRUNO, FABIO):
            self.assertEqual((await (await self.tab(person)).get(path)).status_code, 403)

    async def test_the_loop_survives_anything(self):
        with (
            patch.object(OfferEvaluator, "_decide", side_effect=RuntimeError("detalhe")),
            self.assertLogs("app.jobs", "WARNING") as logs,
        ):
            await self.prepare()
            await self.follow()
        self.assertNotIn("detalhe", str(logs.output))
        self.assertEqual(self.outcomes(), [None])


if __name__ == "__main__":
    unittest.main()
