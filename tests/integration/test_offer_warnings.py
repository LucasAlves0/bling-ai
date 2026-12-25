"""Um aviso do navegador toca uma vez, para quem o pediu, e um de cada vez (D9-04 da auditoria)."""

import asyncio
import unittest

import psycopg
from access_support import identity
from push_support import FakeChrome
from session_support import ANA, SETTINGS
from test_offer_inbox import DEVICE, InboxTestCase

from app.access import computers
from app.access.sessions import limits
from app.config import AdminDatabase
from app.offers.push import Answer, Outcome


class ReceiptTests(InboxTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.page = await self.seller()
        await self.allow(self.page)

    async def ring(self, order: int = 501) -> str:
        await self.sell(order)
        await self.pusher.deliver()
        return self.transport.sent[-1][1]

    async def test_the_same_warning_is_shown_once(self):
        push = await self.ring()
        answers = await asyncio.gather(*(self.received(self.page, push) for _ in range(4)))
        self.assertEqual(sorted(answers), [False, False, False, True])
        self.assertFalse(await self.received(self.page, push))

    async def test_a_warning_that_was_not_sent_is_not_shown(self):
        await self.sell()
        push = str(self.value("SELECT id FROM offer_pushes"))
        self.assertFalse(await self.received(self.page, push))
        await self.pusher.deliver()
        self.assertTrue(await self.received(self.page, push))

    async def test_a_late_warning_of_an_ended_subscription_is_silent(self):
        push = await self.ring()
        await self.page.post(f"{DEVICE}/desligamento")
        self.assertFalse(await self.received(self.page, push))
        # Ligar de novo é outra inscrição: a anterior não volta com ela.
        await self.allow(self.page, FakeChrome("navegador-2"))
        self.assertFalse(await self.received(self.page, push))

    async def test_leaving_or_losing_the_computer_is_silent(self):
        push = await self.ring()
        await computers.remove_computer(self.database, identity(ANA), self.seat_id)
        self.assertFalse(await self.received(self.page, push))

    async def test_an_answer_lost_on_the_way_does_not_ring_twice(self):
        """O serviço não respondeu, mas o aviso pode ter chegado. A repetição usa o mesmo identificador."""
        self.transport.answers = [Answer(Outcome.RETRY, "sem_resposta")]
        push = await self.ring()
        self.assertTrue(await self.received(self.page, push))
        self.query("UPDATE offer_pushes SET claimed_at = claimed_at - interval '20 seconds'")
        await self.pusher.deliver()
        self.assertEqual({sent for _, sent, _ in self.transport.sent}, {push})
        self.assertFalse(await self.received(self.page, push))


class QuietTests(InboxTestCase):
    CLAIM = "SELECT push FROM claim_offer_push(true, %s, %s)"

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.allow(await self.seller())

    async def test_two_workers_do_not_ring_the_same_person_together(self):
        for order in (501, 502):
            await self.sell(order)
        times = tuple(limits(SETTINGS).values())
        options = self.settings(AdminDatabase).connection("envio")
        with psycopg.connect(**options) as one, psycopg.connect(**options) as other:
            first = one.execute(self.CLAIM, times).fetchone()  # ainda não confirmou: o outro não vê o envio dela
            second = await asyncio.to_thread(lambda: other.execute(self.CLAIM, times).fetchone())
            one.commit()
            self.assertEqual((first[0] is not None, second), (True, (None,)))
            other.commit()
        await self.pusher.deliver()
        self.assertEqual(sorted(state for state, _ in self.states()), ["sending", "skipped"])

    async def test_a_retry_also_counts_as_ringing(self):
        await self.sell(501)
        self.transport.answers = [Answer(Outcome.RETRY, "sem_resposta")]
        await self.pusher.deliver()
        self.query("UPDATE offer_pushes SET sent_at = now() - interval '2 minutes', claimed_at = NULL")
        await self.pusher.deliver()
        await self.sell(502)
        await self.pusher.deliver()
        self.assertEqual([state for state, _ in self.states()], ["accepted", "skipped"])


if __name__ == "__main__":
    unittest.main()
