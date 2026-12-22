"""Validade de um aviso: o que o torna obsoleto antes da entrega ou antes de um reenvio."""

import asyncio
import unittest
from unittest.mock import patch

from experiments.pos_monitoring import monitor
from experiments.pos_monitoring.simulator import DONE
from experiments.pos_monitoring.tests.support import STORE_A, STORE_B, A, B, PosTestCase, X, Y, Z


class ValidityTestCase(PosTestCase):
    """Cada mudança recebe (dispositivo, venda) e precisa tornar o aviso obsoleto."""

    async def remove_trigger(self, device, sale) -> None:
        await sale.set(X, 0)

    async def add_suggestion(self, device, sale) -> None:
        await sale.set(Y, 1)

    async def close(self, device, sale) -> None:
        await sale.status(DONE)

    async def delete(self, device, sale) -> None:
        await sale.delete()

    async def change_seller(self, device, sale) -> None:
        await sale.seller(B)

    async def change_store(self, device, sale) -> None:
        await sale.store(STORE_B)

    async def pause(self, device, sale) -> None:
        self.runtime.devices.pause(device, True)
        self.runtime.devices.pause(device, False)  # voltar a receber não traz o antigo de volta

    async def switch_off(self, device, sale) -> None:
        await self.panel.post("/api/avisos", json={"ligados": False})

    async def switch_off_and_on(self, device, sale) -> None:
        await self.panel.post("/api/avisos", json={"ligados": False})
        await self.panel.post("/api/avisos", json={"ligados": True})

    async def failed_read(self, device, sale) -> None:
        self.bling.failures = 3  # algo mudou, mas não foi possível saber o quê
        await sale.set(Z, 1)

    async def order_not_found(self, device, sale) -> None:
        message = await sale.set(Z, 1, notify=False)
        self.bling.orders.pop(sale.id)
        await self.sim.send(message)

    async def divergent_detail(self, device, sale) -> None:
        sale.delay_detail(9)
        await sale.set(Z, 1)

    CHANGES = (
        "remove_trigger",
        "add_suggestion",
        "close",
        "delete",
        "change_seller",
        "change_store",
        "pause",
        "switch_off",
        "switch_off_and_on",
        "failed_read",
        "order_not_found",
        "divergent_detail",
    )

    async def notified(self):
        device, sale = self.pair(A, STORE_A), self.sim.sale(A, STORE_A)
        await sale.set(X, 1)
        await self.monitor.idle()
        self.assertEqual(len(self.notices(device)), 1)
        return device, sale


class PendingNoticeTests(ValidityTestCase):
    async def play(self, change: str) -> None:
        device, sale = await self.notified()
        await getattr(self, change)(device, sale)
        await self.monitor.idle()
        self.assertEqual(await self.delivered(device), [])


class UnconfirmedNoticeTests(ValidityTestCase):
    async def play(self, change: str) -> None:
        device, sale = await self.notified()
        first = await self.delivered(device)  # saiu pelo canal, mas o recibo nunca chegou
        self.assertEqual(len(first), 1)
        await getattr(self, change)(device, sale)
        await self.monitor.idle()
        self.assertEqual(await self.delivered(device), [])
        self.assertEqual(await self.delivered(device), [])  # nem na segunda reconexão


def _test(change: str):
    async def test(self) -> None:
        await self.play(change)

    return test


for _change in ValidityTestCase.CHANGES:
    setattr(PendingNoticeTests, f"test_{_change}", _test(_change))
    setattr(UnconfirmedNoticeTests, f"test_{_change}", _test(_change))


class QueueTests(ValidityTestCase):
    async def test_nothing_leaves_while_a_newer_event_waits(self):
        for already_sent in (False, True):
            for change, expected in (("remove_trigger", 0), ("unrelated", 1)):
                with self.subTest(already_sent=already_sent, change=change):
                    self.bling.latency = 0
                    device, sale = await self.notified()
                    if already_sent:
                        await self.delivered(device)
                    self.bling.latency = 0.2
                    await (sale.set(X, 0) if change == "remove_trigger" else sale.set(Z, 1))
                    self.assertEqual(await self.delivered(device), [])  # o evento não diz o que mudou
                    await self.monitor.idle()
                    self.assertEqual(len(await self.delivered(device)), expected)

    async def test_a_held_notice_leaves_as_soon_as_the_order_is_confirmed(self):
        device, sale = await self.notified()
        self.bling.latency = 0.05
        await sale.set(Z, 1)
        stream = self.runtime.devices.stream(device)
        self.assertEqual((await anext(stream))[0], "conectado")
        async with asyncio.timeout(2):  # bem antes do próximo pulso do canal
            self.assertEqual((await anext(stream))[0], "aviso")
        await stream.aclose()

    async def test_validity_does_not_cost_extra_requests(self):
        device, _ = await self.notified()
        requests = self.runtime.reader.requests
        for _ in range(3):
            await self.delivered(device)
        self.assertEqual(self.runtime.reader.requests, requests)

    async def test_event_refused_by_a_full_queue_holds_the_notice(self):
        device, sale = await self.notified()
        with patch.object(monitor, "MAX_WAITING_EVENTS", 0):
            message = await sale.set(X, 0, notify=False)
            self.assertEqual(await self.sim.send(message), 503)
        self.assertEqual(await self.delivered(device), [])
        await self.sim.send(message)  # a nova tentativa do Bling
        await self.monitor.idle()
        self.assertEqual(self.notices(device)[0].withdrawn, "sem_oportunidade")

    async def test_notice_of_a_forgotten_order_does_not_leave(self):
        device, _ = await self.notified()
        with patch.object(monitor, "MAX_ORDERS", 1):
            await self.sim.sale(B).set(Z, 1)
            await self.monitor.idle()
        self.assertEqual(await self.delivered(device), [])

    async def test_notice_never_leaves_through_the_device_of_another_seller(self):
        await self.notified()
        other, notice = self.pair(B), next(iter(self.monitor._orders.values())).notice
        self.runtime.devices.push(other, notice)
        self.assertEqual(await self.delivered(other), [])

    async def test_sale_that_becomes_inactive_holds_the_notice(self):
        device, _ = await self.notified()
        self.notices(device)[0].expires_at += 3600
        self.clock.extra = 21 * 60
        self.assertEqual(await self.delivered(device), [])


class WithdrawnNoticeTests(ValidityTestCase):
    async def test_a_sent_notice_is_not_reported_as_recalled(self):
        device, sale = await self.notified()
        notice = (await self.delivered(device))[0]
        await sale.set(X, 0)
        await self.monitor.idle()
        self.assertEqual((notice.status, notice.withdrawn), ("enviado", "sem_oportunidade"))
        counters = self.metrics.counters
        self.assertEqual((counters["avisos_sem_reenvio"], counters["avisos_cancelados"]), (1, 0))
        self.assertTrue(self.monitor.receipt(notice, "exibido", self.clock.now(), 5))  # a página já tinha mostrado
        self.assertEqual((counters["avisos_exibidos"], counters["recibos_de_avisos_ja_invalidos"]), (1, 1))

    async def test_a_confirmed_notice_is_left_alone(self):
        device, sale = await self.notified()
        notice = (await self.delivered(device))[0]
        self.monitor.receipt(notice, "exibido", self.clock.now(), 5)
        await sale.set(X, 0)
        await self.monitor.idle()
        self.assertEqual((notice.status, notice.withdrawn), ("exibido", None))

    async def test_a_new_opportunity_after_a_withdrawal_gets_a_new_notice(self):
        device, sale = await self.notified()
        await sale.set(X, 0)
        await self.monitor.idle()
        await sale.set(X, 1)
        await self.monitor.idle()
        old, new = self.notices(device)
        self.assertEqual([n is new for n in await self.delivered(device)], [True])
        self.assertEqual(old.withdrawn, "sem_oportunidade")


class ClearTests(ValidityTestCase):
    async def test_event_received_during_a_clear_is_processed_afterwards(self):
        self.bling.latency = 0.05
        await self.sim.sale().set(Z, 1)
        await self.reading()
        clearing = asyncio.create_task(self.monitor.clear())
        await asyncio.sleep(0)
        await self.sim.sale().set(X, 1)
        await clearing
        await self.monitor.idle()
        self.assertEqual(self.results(), [("processado", "sem_dispositivo")])


class StoreTests(ValidityTestCase):
    async def test_store_of_the_event_must_match_the_detail(self):
        for store in (None, STORE_A):
            with self.subTest(paired_store=store):
                device = self.pair(A, store)
                message = await self.sim.sale(A, STORE_A).set(X, 1, notify=False)
                message["data"]["loja"]["id"] = STORE_B
                await self.sim.send(message)
                await self.monitor.idle()
                self.assertEqual(await self.delivered(device), [])
                self.assertEqual(self.last().reason, "detalhe_divergente")

    async def test_event_without_seller_or_store_disagrees_with_a_detail_that_has_them(self):
        # O Bling usa 0 para "sem vínculo". Já um campo ausente não anuncia nada.
        for field in ("vendedor", "loja"):
            for value, expected in (({"id": 0}, 0), (None, 1)):
                with self.subTest(field=field, value=value):
                    device = self.pair(A)
                    message = await self.sim.sale().set(X, 1, notify=False)
                    message["data"][field] = value
                    await self.sim.send(message)
                    await self.monitor.idle()
                    self.assertEqual(len(await self.delivered(device)), expected)

    async def test_unit_change_replaces_a_waiting_notice(self):
        # A unidade só existe no detalhe: não há como compará-la com o evento.
        device, sale = await self.notified()
        old = self.notices(device)[0]
        sale.order["loja"]["unidadeNegocio"] = {"id": 5}
        await sale.set(Z, 1)
        await self.monitor.idle()
        self.assertEqual([n is old for n in await self.delivered(device)], [False])


class AuthorizedCompanyTests(ValidityTestCase):
    changes = {"mode": "real", "bling_client_id": "cliente", "company_id": ""}

    async def reauthorize(self):
        async def token(reader, form):
            return "a", "b"

        url = (await self.panel.post("/api/bling/autorizacao")).json()["url"]
        state = url.rsplit("state=", 1)[1]
        with patch.object(type(self.runtime.reader), "_request_token", token):
            return await self.panel.get("/oauth/callback", params={"code": "c", "state": state})

    async def asyncSetUp(self) -> None:
        with patch("experiments.pos_monitoring.monitor.Monitor.prepare"):
            await super().asyncSetUp()
        self.monitor.settings.trigger_code, self.monitor.settings.suggestion_code = X, Y
        self.assertEqual((await self.reauthorize()).status_code, 200)

    async def test_same_company_keeps_the_pairings(self):
        device, _ = await self.notified()
        self.assertEqual((await self.reauthorize()).status_code, 200)
        self.assertIsNone(device.ended)

    async def test_another_company_starts_from_zero(self):
        device, sale = await self.notified()
        self.bling.company = "empresa-ficticia-0002"
        self.assertEqual((await self.reauthorize()).status_code, 200)
        self.assertEqual((self.monitor.company_id, device.ended), ("empresa-ficticia-0002", "encerrado"))
        self.assertEqual((len(self.monitor.timeline), self.monitor.sellers), (0, {}))
        self.assertEqual(await self.sim.send(sale.message()), 403)  # evento da empresa anterior

    async def test_while_the_company_is_unknown_nothing_leaves_and_events_wait(self):
        device, sale = await self.notified()
        self.bling.latency = 0.1
        change = asyncio.create_task(self.reauthorize())
        while self.monitor.company_id is not None:  # noqa: ASYNC110 (condição do monitor)
            await asyncio.sleep(0.001)
        self.assertEqual(await self.delivered(device), [])
        self.assertEqual(await self.sim.send(sale.message()), 503)
        await change
        self.assertEqual(len(await self.delivered(device)), 1)  # era a mesma empresa

    async def test_company_of_an_older_authorization_is_ignored(self):
        self.bling.latency = 0.05
        old = asyncio.create_task(self.reauthorize())
        while self.monitor.company_id is not None:  # noqa: ASYNC110 (condição do monitor)
            await asyncio.sleep(0.001)
        self.runtime.reader.grant += 1  # alguém autorizou de novo durante a leitura
        await old
        self.assertIsNone(self.monitor.company_id)

    async def test_configured_company_refuses_another_account(self):
        self.monitor.settings.company_id = "empresa-ficticia-0009"
        response = await self.reauthorize()
        self.assertEqual(response.status_code, 502)
        self.assertIn("empresa_diferente_da_configurada", response.text)
        self.assertFalse(self.runtime.reader.authorized)


if __name__ == "__main__":
    unittest.main()
