"""Ligar os avisos, retomar ou parear vale só para eventos recebidos depois, e não para os da fila."""

import unittest
from contextlib import asynccontextmanager
from datetime import timedelta

from experiments.pos_monitoring.tests.support import A, B, PosTestCase, X, Z


class ActivationTestCase(PosTestCase):
    async def switch(self, on: bool) -> None:
        self.assertEqual((await self.panel.post("/api/avisos", json={"ligados": on})).status_code, 200)

    @asynccontextmanager
    async def blocked_read(self, sale):
        """Envia um evento com X e segura a consulta dele: o `with` roda com o evento no meio do caminho."""
        async with self.blocked("order") as reading:
            await sale.set(X, 1)
            await reading.wait()
            yield

    async def assert_silent(self, *devices) -> None:
        for device in devices:
            self.assertEqual(await self.delivered(device), [])
        self.assertEqual(self.last().reason, "evento_anterior_a_ativacao")


class SwitchTests(ActivationTestCase):
    async def test_event_received_before_switching_off_and_on(self):
        device, sale = self.pair(), self.sim.sale()
        async with self.blocked_read(sale):
            await self.switch(False)
            await self.switch(True)
        await self.assert_silent(device)

    async def test_event_received_while_off(self):
        device, sale = self.pair(), self.sim.sale()
        await self.switch(False)
        async with self.blocked_read(sale):
            await self.switch(True)
        await self.assert_silent(device)

    async def test_old_event_still_updates_the_order(self):
        device, sale = self.pair(), self.sim.sale()
        async with self.blocked_read(sale):
            await self.switch(False)
            await self.switch(True)
        record = self.last()
        self.assertEqual((record.result, record.activity, record.snapshot.has(X)), ("processado", "ativa", True))
        await sale.set(Z, 1)  # evento novo: a diferença parte do que o antigo registrou
        await self.monitor.idle()
        self.assertEqual([(c.kind, c.code) for c in self.last().changes], [("produto_adicionado", Z)])
        self.assertEqual(len(await self.delivered(device)), 1)

    async def test_new_event_during_the_old_read_notifies_once(self):
        device, sale = self.pair(), self.sim.sale()
        async with self.blocked_read(sale):
            await self.switch(False)
            await self.switch(True)
            await sale.set(X, 2)
        self.assertEqual(len(await self.delivered(device)), 1)
        self.assertEqual(self.runtime.reader.requests, self.requests_of_preparation + 2)  # uma por leitura

    async def test_group_follows_its_most_recent_reception(self):
        # Os dois eventos esperam a vez e viram uma leitura só.
        for received_after, expected in ((False, 0), (True, 1)):
            with self.subTest(received_after=received_after):
                device, sale = self.pair(), self.sim.sale()
                before = self.runtime.reader.requests
                async with self.blocked("turn"):
                    await sale.set(X, 1)
                    if not received_after:
                        await sale.set(X, 2)
                    await self.switch(False)
                    await self.switch(True)
                    if received_after:
                        await sale.set(X, 2)
                self.assertEqual(self.runtime.reader.requests - before, 1)
                self.assertEqual(len(await self.delivered(device)), expected)

    async def test_group_counts_reception_and_not_the_date_of_the_event(self):
        device, sale = self.pair(), self.sim.sale()
        # O evento de data mais nova representa o grupo, mas quem chegou por último é o outro.
        later = await sale.set(X, 1, notify=False)
        earlier = later | {"eventId": "outro", "date": (self.clock.now() - timedelta(seconds=9)).isoformat()}
        async with self.blocked("turn"):
            await self.sim.send(later)
            await self.switch(False)
            await self.switch(True)
            await self.sim.send(earlier)
        self.assertEqual([r.result for r in self.monitor.timeline], ["aviso_criado", "agrupado"])
        self.assertEqual(len(await self.delivered(device)), 1)

    async def test_switching_on_what_is_on_changes_nothing(self):
        device, sale = self.pair(), self.sim.sale()
        async with self.blocked_read(sale):
            await self.switch(True)
            await self.switch(True)
        self.assertEqual(len(await self.delivered(device)), 1)

    async def test_switching_on_again_keeps_a_waiting_notice(self):
        device, sale = self.pair(), self.sim.sale()
        await sale.set(X, 1)
        await self.monitor.idle()
        await self.switch(True)
        self.assertEqual(len(await self.delivered(device)), 1)

    async def test_no_event_is_new_after_a_clear(self):
        await self.sim.sale().set(X, 1)
        await self.monitor.idle()
        await self.switch(False)
        await self.switch(True)
        await self.monitor.clear()
        device, sale = self.pair(), self.sim.sale()
        await sale.set(X, 1)  # o primeiro evento depois da limpeza é novo
        await self.monitor.idle()
        self.assertEqual(len(await self.delivered(device)), 1)

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.requests_of_preparation = self.runtime.reader.requests


class DeviceTests(ActivationTestCase):
    """A mesma regra, por dispositivo: pausar, revogar e parear de novo."""

    async def test_pause_and_resume_during_the_read(self):
        device, sale = self.pair(), self.sim.sale()
        async with self.blocked_read(sale):
            self.runtime.devices.pause(device, True)
            self.runtime.devices.pause(device, False)
        await self.assert_silent(device)

    async def test_event_received_while_paused(self):
        device, sale = self.pair(), self.sim.sale()
        self.runtime.devices.pause(device, True)
        async with self.blocked_read(sale):
            self.runtime.devices.pause(device, False)
        await self.assert_silent(device)

    async def test_resuming_what_is_not_paused_changes_nothing(self):
        device, sale = self.pair(), self.sim.sale()
        async with self.blocked_read(sale):
            self.runtime.devices.pause(device, False)
        self.assertEqual(len(await self.delivered(device)), 1)

    async def test_revoked_and_paired_again_during_the_read(self):
        old, sale = self.pair(), self.sim.sale()
        async with self.blocked_read(sale):
            self.runtime.devices.revoke(old.id)
            new = self.pair()
        await self.assert_silent(old, new)

    async def test_pairing_replaced_during_the_read(self):
        old, sale = self.pair(label="Caixa 1"), self.sim.sale()
        async with self.blocked_read(sale):
            new = self.pair(label="Caixa 2")
        await self.assert_silent(old, new)

    async def test_first_pairing_during_the_read(self):
        sale = self.sim.sale()
        async with self.blocked_read(sale):
            device = self.pair()
        await self.assert_silent(device)

    async def test_the_other_device_is_not_affected(self):
        paused, other = self.pair(A), self.pair(B)
        async with self.blocked_read(self.sim.sale(B)):
            self.runtime.devices.pause(paused, True)
            self.runtime.devices.pause(paused, False)
        self.assertEqual(len(await self.delivered(other)), 1)

    async def test_new_event_after_each_operation_notifies(self):
        devices = self.runtime.devices
        for name in ("retomada", "pareamento"):
            with self.subTest(name):
                device = self.pair()
                if name == "retomada":
                    devices.pause(device, True)
                    devices.pause(device, False)
                await self.sim.sale().set(X, 1)
                await self.monitor.idle()
                self.assertEqual(len(await self.delivered(device)), 1)


if __name__ == "__main__":
    unittest.main()
