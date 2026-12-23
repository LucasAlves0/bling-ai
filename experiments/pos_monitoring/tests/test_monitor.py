"""Ciclo de vida do pedido, regra fictícia e escolha do destino, com os cenários do simulador."""

import asyncio
import json
import unittest
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from experiments.pos_monitoring import monitor
from experiments.pos_monitoring.simulator import DONE, OPEN, PERSONAL_DATA, SCENARIOS
from experiments.pos_monitoring.tests.support import SECRET, STORE_A, STORE_B, A, B, PosTestCase, X, Y, Z

# Cenário: avisos para A, avisos para B e o que mais precisa ter acontecido.
EXPECTED = {
    "venda_completa": (1, 0, {}),
    "dois_vendedores": (1, 1, {}),
    "varios_pedidos": (2, 0, {}),
    "vendedor_tardio": (1, 0, {"sem_vendedor": 1}),
    "troca_de_vendedor": (0, 1, {}),
    "duplicados": (1, 0, {"aceitos": 1, "duplicados": 4}),
    "fora_de_ordem": (1, 0, {"resultado_fora_de_ordem": 1}),
    "evento_atrasado": (0, 0, {"evento_atrasado": 1}),
    "assinatura_invalida": (0, 0, {"assinatura": 2, "aceitos": 0}),
    "outra_empresa": (0, 0, {"empresa": 1, "aceitos": 0}),
    "mudancas_rapidas": (1, 0, {"aceitos": 8}),
    "cancelamento": (0, 0, {"pedido_encerrada": 1}),
    "exclusao": (0, 0, {"resultado_pedido_excluido": 2}),
    "detalhe_atrasado": (1, 0, {"detalhe_atrasado": 1}),
    "bling_indisponivel": (1, 0, {}),
    "complemento_presente": (0, 0, {}),
    # Sem a página aberta, o aviso criado é retirado antes de sair.
    "produto_removido": (1, 0, {"avisos_cancelados": 1}),
    "complemento_incluido": (1, 0, {"avisos_cancelados": 1}),
    "consulta_lenta": (1, 0, {}),
    "aviso_em_dez_segundos": (1, 0, {}),
}


class ScenarioTests(PosTestCase):
    async def play(self, name: str) -> None:
        a, b = self.pair(A), self.pair(B)
        await self.sim.run(name)
        await self.monitor.idle()
        to_a, to_b, counted = EXPECTED[name]
        self.assertEqual((len(self.notices(a)), len(self.notices(b))), (to_a, to_b))
        metrics = self.metrics.counters + self.metrics.suppressed + self.metrics.rejected
        for counter, value in counted.items():
            self.assertEqual(metrics[counter], value, counter)
        self.assertNotIn("erro_interno", [result for result, _ in self.results()])

    def test_every_scenario_is_covered(self):
        self.assertEqual(set(EXPECTED), set(SCENARIOS))


def _scenario_test(name: str):
    async def test(self: ScenarioTests) -> None:
        await self.play(name)

    return test


for _name in EXPECTED:
    setattr(ScenarioTests, f"test_{_name}", _scenario_test(_name))


class LifecycleTests(PosTestCase):
    async def send(self, awaitable) -> monitor.Received:
        await awaitable
        await self.monitor.idle()
        return self.last()

    async def test_changes_seen_through_the_whole_flow(self):
        sale = self.sim.sale()
        kinds = lambda record: [(c.kind, c.code, c.before, c.after) for c in record.changes]  # noqa: E731
        self.assertEqual(kinds(await self.send(sale.set(Z, 1))), [("primeira_leitura", Z, None, "1")])
        self.assertEqual(kinds(await self.send(sale.set(X, 1))), [("produto_adicionado", X, None, "1")])
        self.assertEqual(kinds(await self.send(sale.set(Z, 3))), [("quantidade", Z, "1", "3")])
        self.assertEqual(kinds(await self.send(sale.set(Z, 0))), [("produto_removido", Z, "3", None)])
        self.assertEqual(kinds(await self.send(sale.set(Z, 1))), [("produto_adicionado", Z, None, "1")])
        self.assertEqual(kinds(await self.send(sale.discount(5)))[0][0], "desconto_do_pedido")
        closed = await self.send(sale.status(DONE))
        self.assertEqual((kinds(closed)[0][0], closed.activity), ("situacao", "encerrada"))

    async def test_twenty_minutes_without_changes_make_the_sale_inactive(self):
        self.pair()
        sale = self.sim.sale()
        self.assertEqual((await self.send(sale.set(Z, 1))).activity, "ativa")
        self.clock.extra = 19 * 60
        self.assertEqual((await self.send(self.sim.send(self._now(sale)))).activity, "ativa")
        self.clock.extra = 21 * 60
        record = await self.send(self.sim.send(self._now(sale)))
        # Um evento sem mudança não renova a janela: o que conta é a última mudança observada.
        self.assertEqual((record.changes, record.activity), ([], "inativa"))
        # Uma mudança reativa a venda; o tempo total de atendimento não importa.
        await sale.set(X, 1, notify=False)
        record = await self.send(self.sim.send(self._now(sale)))
        self.assertEqual((record.activity, record.result), ("ativa", "aviso_criado"))

    def _now(self, sale) -> dict:
        return sale.message() | {"date": self.clock.now().isoformat(timespec="seconds")}

    async def test_unchanged_product_does_not_notify_an_inactive_sale(self):
        sale = self.sim.sale()
        await self.send(sale.set(X, 1))
        self.pair()
        self.clock.extra = 21 * 60
        record = await self.send(self.sim.send(self._now(sale)))
        self.assertEqual((record.result, record.reason), ("processado", "pedido_inativa"))

    async def test_unknown_status_is_never_treated_as_open(self):
        self.pair()
        sale = self.sim.sale()
        sale.order["situacao"] = {"id": 999, "valor": 0}
        record = await self.send(sale.set(X, 1))
        self.assertEqual((record.activity, record.reason), ("situacao_desconhecida",) * 2)

    async def test_status_created_during_the_experiment_is_read_again(self):
        self.pair()
        self.monitor.statuses.pop(OPEN)
        self.assertEqual((await self.send(self.sim.sale().set(X, 1))).activity, "situacao_desconhecida")
        self.clock.extra = monitor.STATUS_REFRESH_SECONDS + 1
        sale = self.sim.sale()
        await sale.set(X, 1, notify=False)
        self.assertEqual((await self.send(self.sim.send(self._now(sale)))).result, "aviso_criado")

    async def test_events_during_a_read_share_the_next_one(self):
        self.bling.latency = 0.15
        sale = self.sim.sale()
        await sale.set(Z, 1)
        await self.reading()
        for quantity in range(2, 11):
            await sale.set(Z, quantity)
        await self.monitor.idle()
        self.assertEqual(sum("/pedidos/" in call for call in self.bling.calls), 2)
        self.assertEqual([r.result for r in self.monitor.timeline].count("agrupado"), 8)
        self.assertEqual(self.monitor.describe(self.last(), codes=True)["requisicoes"], 1)

    async def test_events_waiting_for_the_rate_limit_join_the_same_read(self):
        self.pair()
        sale = self.sim.sale()
        async with self.blocked("turn") as waiting:
            await sale.set(X, 1)
            await waiting.wait()
            await sale.set(X, 2)
            await sale.set(X, 3)
        self.assertEqual([r.result for r in self.monitor.timeline], ["agrupado", "agrupado", "aviso_criado"])

    async def test_grouping_keeps_the_mark_and_measures_from_the_oldest_event(self):
        device = self.pair()
        self.monitor.mark("incluir X")
        sale = self.sim.sale()
        async with self.blocked("turn"):
            await sale.set(X, 1)
            self.clock.extra = 5
            await sale.set(X, 2)
        notice = (await self.delivered(device))[0]
        self.monitor.receipt(notice, "exibido", self.clock.now(), 1)
        times = self.last().times
        for stage in ("obter_detalhe", "receptor", "total_estimado", "total_desde_acao"):
            self.assertGreaterEqual(times[stage], 5000, stage)

    async def test_detail_that_never_matches_stops_after_three_reads(self):
        sale = self.sim.sale()
        await self.send(sale.set(Z, 1))
        sale.delay_detail(9)
        record = await self.send(sale.set(Z, 2))
        self.assertEqual((record.queries, record.reason), (3, "detalhe_divergente"))
        self.assertEqual(self.metrics.counters["detalhe_divergente"], 1)

    async def test_detail_that_disagrees_about_the_seller_notifies_nobody(self):
        a, b = self.pair(A), self.pair(B)
        sale = self.sim.sale(A)
        await sale.set(X, 1, notify=False)
        sale.delay_detail(9)
        record = await self.send(sale.seller(B))  # o evento diz B; o detalhe ainda diz A
        self.assertEqual((record.result, record.reason), ("processado", "detalhe_divergente"))
        self.assertEqual(self.notices(a) + self.notices(b), [])

    async def test_failure_is_recorded_and_the_next_event_recovers(self):
        self.pair()
        self.bling.failures = 3
        sale = self.sim.sale()
        record = await self.send(sale.set(X, 1))
        self.assertEqual((record.result, record.reason), ("consulta_falhou", "bling_indisponivel"))
        self.assertEqual((await self.send(sale.set(X, 2))).result, "aviso_criado")

    async def test_missing_order(self):
        sale = self.sim.sale()
        message = await sale.set(X, 1, notify=False)
        self.bling.orders.clear()
        self.assertEqual((await self.send(self.sim.send(message))).result, "pedido_inexistente")

    async def test_unexpected_error_does_not_stop_other_orders(self):
        with patch.object(monitor, "diff", side_effect=KeyError(PERSONAL_DATA)), self.assertLogs() as log:
            self.assertEqual((await self.send(self.sim.sale().set(X, 1))).result, "erro_interno")
        self.assertNotIn(PERSONAL_DATA, "".join(log.output))
        self.assertEqual((await self.send(self.sim.sale().set(X, 1))).reason, "sem_dispositivo")

    async def test_memory_is_bounded(self):
        with patch.multiple(monitor, MAX_ORDERS=3, MAX_EVENT_IDS=4):
            for _ in range(8):
                await self.send(self.sim.sale().set(Z, 1))
        summary = self.monitor.summary()
        self.assertEqual((summary["pedidos_observados"], summary["ids_guardados"]), (3, 4))
        self.assertEqual(self.monitor.timeline.maxlen, monitor.TIMELINE_SIZE)

    async def test_event_ids_are_forgotten_after_the_retry_period(self):
        await self.send(self.sim.sale().set(Z, 1))
        self.clock.extra = monitor.DEDUP_SECONDS + 1
        self.monitor.ends_at += monitor.DEDUP_SECONDS
        await self.send(self.sim.sale().set(Z, 1))
        self.assertEqual(self.monitor.summary()["ids_guardados"], 1)

    async def test_clear_forgets_orders_people_and_pairings(self):
        device = self.pair()
        await self.send(self.sim.sale().set(X, 1))
        self.bling.latency = 5
        await self.sim.sale().set(X, 1)
        await asyncio.sleep(0)
        await self.monitor.clear()
        self.assertEqual((len(self.monitor.timeline), self.monitor.sellers, device.ended), (0, {}, "encerrado"))
        self.assertEqual(self.monitor.summary()["eventos_na_fila"], 0)


class DestinationTests(PosTestCase):
    async def reason(self, sale=None, **pairing: object) -> str | None:
        sale = sale or self.sim.sale()
        await sale.set(X, 1)
        await self.monitor.idle()
        return self.last().reason

    async def test_notice_goes_only_to_the_paired_seller(self):
        a, b = self.pair(A), self.pair(B)
        await asyncio.gather(*(self.sim.sale(seller).set(X, 1) for seller in (A, B, A, B, A)))
        await self.monitor.idle()
        self.assertEqual((len(self.notices(a)), len(self.notices(b))), (3, 2))
        for device, seller in ((a, A), (b, B)):
            for notice in self.notices(device):
                self.assertEqual(notice.context["record"].snapshot.seller_id, seller)

    async def test_doubt_about_the_destination_means_no_notice(self):
        self.assertEqual(await self.reason(), "sem_dispositivo")
        a, b = self.pair(A, STORE_A), self.pair(B)
        self.assertEqual(await self.reason(self.sim.sale(None)), "sem_vendedor")
        self.assertEqual(await self.reason(self.sim.sale(A, STORE_B)), "unidade_divergente")
        self.assertEqual(await self.reason(self.sim.sale(999)), "sem_dispositivo")
        a.paused = True
        self.assertEqual(await self.reason(), "dispositivo_pausado")
        self.monitor.notices_on = False
        self.assertEqual(await self.reason(), "avisos_desligados")
        self.assertEqual(self.notices(a) + self.notices(b), [])

    async def test_one_notice_per_order(self):
        device, sale = self.pair(), self.sim.sale()
        await self.reason(sale)
        await self.delivered(device)
        self.assertEqual(await self.reason(sale), "ja_avisado")
        await sale.set(X, 0)
        self.assertEqual(await self.reason(sale), "ja_avisado")
        self.assertEqual(len(self.notices(device)), 1)

    async def test_notice_that_never_left_can_be_replaced(self):
        device, sale = self.pair(), self.sim.sale()
        await sale.set(X, 1)
        await self.monitor.idle()
        self.clock.extra = 61
        self.assertEqual(await self.delivered(device), [])  # venceu antes de o dispositivo se conectar
        self.assertEqual(self.notices(device)[0].status, "expirado")
        message = sale.message() | {"date": self.clock.now().isoformat(timespec="seconds")}
        await self.sim.send(message)
        await self.monitor.idle()
        self.assertEqual(len(await self.delivered(device)), 1)

    async def test_pending_notice_is_canceled_when_it_loses_its_meaning(self):
        for name, action in (
            ("encerrada", lambda sale: sale.status(DONE)),
            ("excluída", lambda sale: sale.delete()),
            ("outro vendedor", lambda sale: sale.seller(B)),
        ):
            with self.subTest(name):
                device, sale = self.pair(), self.sim.sale()
                await sale.set(X, 1)
                await self.monitor.idle()
                await action(sale)
                await self.monitor.idle()
                self.assertEqual(self.notices(device)[0].status, "cancelado")
                self.assertEqual(await self.delivered(device), [])

    async def test_closing_already_in_the_queue_suppresses_the_notice(self):
        self.pair()
        self.bling.latency = 0.15
        sale = self.sim.sale()
        await sale.set(X, 1)
        await self.reading()
        await self.sim.send(sale.message("deleted"))  # chega durante a primeira consulta
        await self.monitor.idle()
        self.assertEqual(self.metrics.suppressed["evento_mais_novo_na_fila"], 1)

    async def test_seller_change_in_the_queue_suppresses_the_notice_to_the_previous_one(self):
        a, b = self.pair(A), self.pair(B)
        self.bling.latency = 0.15
        sale = self.sim.sale(A)
        await sale.set(X, 1)
        await self.reading()
        sale.delay_detail(1)  # a consulta em andamento ainda responde com o vendedor A
        await sale.seller(B)
        await self.monitor.idle()
        self.assertEqual(self.metrics.suppressed["evento_mais_novo_na_fila"], 1)
        self.assertEqual((len(self.notices(a)), len(self.notices(b))), (0, 1))

    async def test_seller_change_cancels_a_waiting_notice_before_the_next_read(self):
        a, sale = self.pair(A), self.sim.sale(A)
        await sale.set(X, 1)
        await self.monitor.idle()
        async with self.blocked():
            await sale.seller(B)
            self.assertEqual(await self.delivered(a), [])  # A se conecta antes de a consulta terminar
            self.assertEqual(self.notices(a)[0].status, "pendente")  # retido até a leitura responder
        self.assertEqual((self.notices(a)[0].status, self.notices(a)[0].withdrawn), ("cancelado", "sem_dispositivo"))
        self.assertEqual(await self.delivered(a), [])

    async def test_leading_zeros_do_not_match_another_product(self):
        self.pair()
        await self.sim.sale().set(X.lstrip("0").rjust(10, "9"), 1)
        await self.monitor.idle()
        self.assertEqual(self.last().reason, "sem_oportunidade")

    async def test_after_the_experiment_a_queued_event_does_not_notify(self):
        self.pair()
        self.bling.latency = 0.02
        await self.sim.sale().set(X, 1)
        self.monitor.ends_at = self.clock.monotonic()
        await self.monitor.idle()
        self.assertEqual(self.last().reason, "experimento_encerrado")


class ObservationOnlyTests(PosTestCase):
    async def test_without_an_authorized_pair_it_only_observes(self):
        self.pair()
        self.monitor.settings.trigger_code = ""
        await self.sim.sale().set(X, 1)
        await self.monitor.idle()
        self.assertEqual((self.last().reason, self.metrics.counters["oportunidades"]), ("sem_oportunidade", 0))


class MeasurementTests(PosTestCase):
    async def test_stages_and_receipt(self):
        device = self.pair()
        self.monitor.mark("incluir X")
        await self.sim.sale().set(X, 1)
        await self.monitor.idle()
        notice = (await self.delivered(device))[0]
        self.assertTrue(self.monitor.receipt(notice, "exibido", self.clock.now(), 12.0))
        self.assertFalse(self.monitor.receipt(notice, "exibido", self.clock.now(), 12.0))  # recibo repetido
        record = self.last()
        self.assertEqual((record.result, record.mark.label), ("aviso_exibido", "incluir X"))
        self.assertEqual(set(record.times), set(monitor.Metrics()._samples) - {"consulta_bling"})
        self.assertEqual(record.times["exibir"], 12.0)
        self.assertEqual(self.metrics.rates()["exibidos_por_enviado"], 1)
        self.monitor.rate(notice, False)
        self.monitor.rate(notice, True)  # só a primeira avaliação vale
        self.assertEqual(self.metrics.rates()["avisos_incorretos_por_avaliado"], 1)

    async def test_old_mark_is_not_used(self):
        self.monitor.mark("esquecida")
        self.clock.extra = monitor.MARK_SECONDS + 1
        await self.sim.sale().set(Z, 1)
        await self.monitor.idle()
        self.assertIsNone(self.last().mark)

    async def test_report_has_no_identifiers(self):
        self.pair(label="Nome digitado")
        self.monitor.mark("texto digitado")
        sale = self.sim.sale()
        await sale.set(X, 1)
        await sale.seller(B)
        await self.monitor.idle()
        text = (await self.panel.get("/api/relatorio")).text
        event = self.last().event
        forbidden = (X, Y, str(sale.id), str(A), str(B), str(STORE_A), event.event_id, SECRET, PERSONAL_DATA)
        for value in (*forbidden, "digitado", self.monitor.company_id):
            self.assertNotIn(value, text)
        self.assertEqual(json.loads(text)["consumo"]["gravado_em_disco_bytes"], 0)

    async def test_event_from_the_future_does_not_break_anything(self):
        message = await self.sim.sale().set(X, 1, notify=False)
        message |= {"eventId": str(uuid.uuid4()), "date": (datetime.now(UTC) + timedelta(hours=1)).isoformat()}
        self.pair()
        self.assertEqual(await self.sim.send(message), 200)
        await self.monitor.idle()
        self.assertEqual(self.last().result, "aviso_criado")


if __name__ == "__main__":
    unittest.main()
