"""Do evento validado ao aviso: deduplicação, consulta agrupada, diferenças, regra e destino.

O webhook só registra e responde; a consulta ao Bling acontece depois, em uma tarefa por
pedido. Eventos que chegam enquanto o pedido está sendo consultado viram uma única consulta
seguinte, porque o detalhe sempre mostra o estado atual.
"""

import asyncio
import logging
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from experiments.pos_monitoring.bling_api import BlingReader, OrderNotFound, ReadFailed, task_requests
from experiments.pos_monitoring.config import PosSettings
from experiments.pos_monitoring.devices import Device, DeviceRegistry, Notice
from experiments.pos_monitoring.metrics import Clock, Metrics, Pseudonyms
from experiments.pos_monitoring.orders import Change, Snapshot, classify, diff, normalize, reflects
from experiments.pos_monitoring.webhook import OrderEvent

logger = logging.getLogger("uvicorn.error")

TITLE = "Bling AI — Oportunidade de venda"
DEDUP_SECONDS = 3 * 24 * 3600  # o Bling tenta entregar por até 3 dias
MAX_EVENT_IDS = 50_000
MAX_ORDERS = 2_000
MAX_WAITING_EVENTS = 1_000
MAX_PARALLEL_ORDERS = 8
TIMELINE_SIZE = 500
STALE_DELAYS = (0.5, 1.0)  # esperas até o detalhe refletir o evento mais recente
STATUS_REFRESH_SECONDS = 600
MARK_SECONDS = 60


# Resultado informado pela página e o contador correspondente. "Solicitado" é o aviso pedido ao
# Chrome sem a confirmação de exibição, como acontece com o modo Não incomodar do Windows.
OUTCOMES = {
    "exibido": "avisos_exibidos",
    "solicitado": "avisos_sem_confirmacao",
    "negado": "avisos_sem_permissao",
    "indisponivel": "avisos_sem_suporte",
    "falho": "avisos_com_erro",
}


class Overloaded(Exception):
    """Fila cheia: o receptor pede uma nova tentativa ao Bling em vez de perder o evento."""


@dataclass(eq=False)
class Received:
    """Um evento aceito e o que aconteceu com ele."""

    number: int
    event: OrderEvent
    received_at: datetime
    received: float
    registered: float
    result: str = "na_fila"
    reason: str | None = None
    changes: list[Change] = field(default_factory=list)
    snapshot: Snapshot | None = None
    status_name: str | None = None
    activity: str | None = None
    queries: int = 0
    times: dict[str, float] = field(default_factory=dict)
    mark: "Mark | None" = None
    notice: Notice | None = None
    latest: int = 0  # número do último evento recebido do grupo, que diz se ele é novo
    oldest: "Received | None" = None  # o primeiro evento do grupo: as esperas contam a partir dele


@dataclass(eq=False)
class Mark:
    """Instante em que uma pessoa disse ter agido no caixa (T0)."""

    label: str
    at: datetime
    monotonic: float


@dataclass(eq=False)
class OrderState:
    snapshot: Snapshot | None = None
    last_event_at: datetime | None = None
    last_activity: float = 0.0
    deleted: bool = False
    status_name: str | None = None
    confirmed: bool = False  # a última leitura refletiu o evento mais novo
    notice: Notice | None = None
    target: tuple[int | None, ...] = ()  # vendedor, loja e unidade para quem o aviso foi criado


class Monitor:
    def __init__(
        self, settings: PosSettings, reader: BlingReader, devices: DeviceRegistry, metrics: Metrics, clock: Clock
    ) -> None:
        self.settings, self.reader, self.devices = settings, reader, devices
        self.metrics, self.clock = metrics, clock
        self.names = Pseudonyms()
        self.company_id: str | None = settings.company_id or None
        self._data_company = self.company_id  # de quem são os dados guardados
        self._preparing = asyncio.Lock()
        self.statuses: dict[int, str] = {}
        self.notices_on = True
        self.ends_at = clock.monotonic() + settings.experiment_hours * 3600
        self._active_names = frozenset(normalize(name) for name in settings.active_statuses.split(","))
        self._statuses_at: float | None = None
        # Nunca volta a zero, nem na limpeza: é o que separa os eventos de antes e de depois.
        self._number = 0
        self._after_event = 0
        devices.may_send, devices.last_event = self.may_send, lambda: self._number
        self._reset()

    def _reset(self) -> None:
        self.sellers: dict[int, str | None] = {}  # vistos nos eventos; o rótulo só existe na simulação
        self.stores: dict[int, str | None] = {}
        self.timeline: deque[Received] = deque(maxlen=TIMELINE_SIZE)
        self._event_ids: OrderedDict[str, float] = OrderedDict()
        self._orders: OrderedDict[int, OrderState] = OrderedDict()
        self._pending: dict[int, list[Received]] = {}
        self._tasks: dict[int, asyncio.Task[None]] = {}
        self._parallel = asyncio.Semaphore(MAX_PARALLEL_ORDERS)
        self._mark: Mark | None = None

    async def clear(self) -> None:
        """Apaga tudo o que veio do Bling. Os contadores e tempos não têm identificadores."""
        tasks = list(self._tasks.values())
        # Primeiro esvazia, depois espera: um evento que chegue durante a espera já é do novo estado.
        self.devices.clear()
        self._reset()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # --- preparação ----------------------------------------------------------------

    async def prepare(self) -> None:
        """Lê da conta autorizada a empresa e as situações. Se a empresa mudou, recomeça do zero.

        Até a empresa ser conhecida, o receptor pede ao Bling que tente mais tarde e nenhum aviso sai.
        """
        self.company_id = None
        async with self._preparing:
            grant = self.reader.grant
            company = await self.reader.company_id()
            if self.reader.grant != grant:
                return  # quem autorizou por último também está na fila para preparar
            if self.settings.company_id and company != self.settings.company_id:
                self.reader.forget_authorization()
                raise ReadFailed("empresa_diferente_da_configurada")
            if self._data_company not in (None, company):
                self.statuses = {}
                await self.clear()
            self.company_id = self._data_company = company
            await self._load_statuses()

    async def _load_statuses(self) -> None:
        self._statuses_at = self.clock.monotonic()
        self.statuses = await self.reader.statuses()

    async def _status_name(self, status_id: int | None) -> str | None:
        if status_id is None:
            return None
        stale = self._statuses_at is None or self.clock.monotonic() - self._statuses_at > STATUS_REFRESH_SECONDS
        if status_id not in self.statuses and stale:
            try:
                await self._load_statuses()
            except ReadFailed as exc:
                logger.warning("PDV: situações não lidas (%s).", exc.reason)
        return self.statuses.get(status_id)

    @property
    def finished(self) -> bool:
        return self.clock.monotonic() >= self.ends_at

    # --- entrada -------------------------------------------------------------------

    def accept(self, event: OrderEvent, received_at: datetime, received: float) -> bool:
        """Registra o evento. False se ele já tinha sido aceito.

        Não há `await` aqui: no laço de eventos do asyncio, conferir e registrar são um passo
        só, então duas entregas simultâneas do mesmo evento não passam as duas.
        """
        now = self.clock.monotonic()
        while self._event_ids and next(iter(self._event_ids.values())) <= now:
            self._event_ids.popitem(last=False)
        if event.event_id in self._event_ids:
            self.metrics.counters["duplicados"] += 1
            return False
        state = self._orders.get(event.order_id)
        if sum(map(len, self._pending.values())) >= MAX_WAITING_EVENTS:
            if state is not None:
                state.confirmed = False  # há uma mudança que só será conhecida na nova tentativa
            raise Overloaded()
        self._event_ids[event.event_id] = now + DEDUP_SECONDS
        if len(self._event_ids) > MAX_EVENT_IDS:
            self._event_ids.popitem(last=False)

        self._number += 1
        record = Received(self._number, event, received_at, received, registered=self.clock.monotonic())
        self.metrics.counters["aceitos"] += 1
        record.times["validar"] = self.metrics.add("validar", record.registered - received)
        record.times["evento_ate_receber"] = self.metrics.add(
            "evento_ate_receber", (received_at - event.sent_at).total_seconds()
        )
        if self._mark is not None and 0 <= received - self._mark.monotonic <= MARK_SECONDS:
            record.mark = self._mark
            record.times["acao_ate_receber"] = self.metrics.add("acao_ate_receber", received - self._mark.monotonic)
        self._mark = None
        self._notice_people(event.seller_id, event.store_id)
        self.timeline.append(record)

        self._pending.setdefault(event.order_id, []).append(record)
        if event.order_id not in self._tasks:
            self._tasks[event.order_id] = asyncio.create_task(self._drain(event.order_id))
        return True

    def mark(self, label: str) -> None:
        """Marca a ação manual; vale para o próximo evento, então só serve para um caixa por vez."""
        self._mark = Mark(label, self.clock.now(), self.clock.monotonic())

    def _notice_people(self, seller_id: int | None, store_id: int | None) -> None:
        if seller_id is not None:
            self.sellers.setdefault(seller_id, None)
        if store_id is not None:
            self.stores.setdefault(store_id, None)

    async def idle(self) -> None:
        """Espera a fila esvaziar; usado pelo simulador e pelos testes."""
        while self._tasks:
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)

    # --- processamento ---------------------------------------------------------------

    async def _drain(self, order_id: int) -> None:
        try:
            while self._pending.get(order_id):
                async with self._parallel:
                    # A vez vem antes da leitura da fila: o que chegar nessa espera entra no grupo.
                    await self.reader.turn()
                    batch = self._pending.pop(order_id)
                    try:
                        await self._process(order_id, batch)
                    except Exception as exc:  # um pedido com problema não pode parar os outros
                        logger.error("PDV: erro inesperado no processamento (%s).", type(exc).__name__)
                        self._finish(batch, "erro_interno")
        finally:
            if self._tasks.get(order_id) is asyncio.current_task():  # depois de uma limpeza, a fila é outra
                self._pending.pop(order_id, None)
                self._tasks.pop(order_id)
                self._release(order_id)

    def _finish(self, records: list[Received], result: str, reason: str | None = None) -> None:
        for record in records:
            record.result, record.reason = result, reason
            self.metrics.counters[f"resultado_{result}"] += 1

    def _state(self, order_id: int) -> OrderState:
        state = self._orders.setdefault(order_id, OrderState())
        self._orders.move_to_end(order_id)
        if len(self._orders) > MAX_ORDERS:
            self._orders.popitem(last=False)
        return state

    async def _process(self, order_id: int, batch: list[Received]) -> None:
        state = self._state(order_id)
        if state.deleted or any(record.event.action == "deleted" for record in batch):
            state.deleted = True  # definitivo: um evento atrasado não ressuscita o pedido
            state.snapshot = None
            self._recheck(state)
            self._finish(batch, "pedido_excluido")
            return

        newest = max(batch, key=lambda record: (record.event.sent_at, record.number))
        others = [record for record in batch if record is not newest]
        if state.last_event_at is not None and newest.event.sent_at < state.last_event_at:
            # O detalhe foi lido depois de um evento mais novo, então já inclui esta mudança.
            self._finish(batch, "fora_de_ordem")
            return
        state.confirmed = False
        self._finish(others, "agrupado")
        newest.oldest = min(batch, key=lambda record: record.number)
        newest.latest = max(record.number for record in batch)
        newest.mark = newest.mark or next((record.mark for record in others if record.mark), None)

        requests_before = task_requests.get()
        try:
            snapshot = await self._read(order_id, newest)
        except OrderNotFound:
            state.snapshot = None
            self._recheck(state)
            self._finish([newest], "pedido_inexistente")
            return
        except ReadFailed as exc:
            logger.warning("PDV: consulta do pedido falhou (%s).", exc.reason)
            self._finish([newest], "consulta_falhou", exc.reason)
            return
        finally:
            newest.queries = task_requests.get() - requests_before
            self.metrics.counters["requisicoes_de_detalhe"] += newest.queries
        read_at = self.clock.monotonic()
        newest.times["obter_detalhe"] = self.metrics.add("obter_detalhe", read_at - newest.oldest.registered)

        newest.changes = diff(state.snapshot, snapshot)
        if newest.changes:
            state.last_activity = read_at
        state.snapshot, state.last_event_at = snapshot, newest.event.sent_at
        newest.snapshot = snapshot
        newest.status_name = state.status_name = await self._status_name(snapshot.status_id)
        newest.activity = self._activity(state)
        self._notice_people(snapshot.seller_id, snapshot.store_id)
        state.confirmed = newest.reason is None
        if state.confirmed:
            self._recheck(state)
        self._finish([newest], "processado", newest.reason)
        self._evaluate(order_id, state, newest, read_at)

    async def _read(self, order_id: int, record: Received) -> Snapshot:
        """Lê o detalhe; se ele ainda não mostra o que o evento anunciou, tenta de novo com limite."""
        for attempt, delay in enumerate((*STALE_DELAYS, None)):
            if attempt:
                await self.reader.turn()
            started = self.clock.monotonic()
            snapshot = await self.reader.order(order_id, waited=True)
            self.metrics.add("consulta_bling", self.clock.monotonic() - started)
            if reflects(snapshot, record.event):
                return snapshot
            self.metrics.counters["detalhe_atrasado"] += 1
            if delay is None or self._pending.get(order_id):
                break  # um evento mais novo já vai provocar outra leitura
            await asyncio.sleep(delay)
        record.reason = "detalhe_divergente"
        self.metrics.counters["detalhe_divergente"] += 1
        return snapshot

    def _activity(self, state: OrderState) -> str:
        idle = self.clock.monotonic() - state.last_activity
        window = self.settings.inactivity_minutes * 60
        return classify(state.status_name, self._active_names, state.deleted, idle, window)

    # --- decisão -------------------------------------------------------------------

    def switch(self, on: bool) -> None:
        """Desligar também retira o que ainda não foi confirmado; religar vale só para o que vier.

        Um evento que já estava na fila continua atualizando o pedido, mas não gera aviso.
        """
        if on and not self.notices_on:
            self._after_event = self._number
        self.notices_on = on
        if not on:
            for device in self.devices.active():
                self.devices.withdraw_all(device, "avisos_desligados")

    def _has_opportunity(self, snapshot: Snapshot) -> bool:
        """Regra fictícia: o produto X está no pedido e o Y não. Nenhum modelo de IA participa."""
        trigger, suggestion = self.settings.trigger_code, self.settings.suggestion_code
        return bool(trigger) and snapshot.has(trigger) and not snapshot.has(suggestion)

    def _ineligible(self, state: OrderState) -> str | None:
        """Por que este pedido não pode ter um aviso agora. Vale ao criar, ao reler e ao enviar."""
        snapshot = state.snapshot
        if self.finished:
            return "experimento_encerrado"
        if not self.notices_on:
            return "avisos_desligados"
        if self.company_id is None:
            return "empresa_desconhecida"
        if snapshot is None:
            return "pedido_excluido"
        activity = self._activity(state)
        if activity != "ativa":
            return f"pedido_{activity}" if activity != "situacao_desconhecida" else activity
        if not self._has_opportunity(snapshot):
            return "sem_oportunidade"
        if snapshot.seller_id is None:
            return "sem_vendedor"
        device = self.devices.for_seller(snapshot.seller_id)
        if device is None:
            return "sem_dispositivo"
        if device.store_id is not None and device.store_id != snapshot.store_id:
            return "unidade_divergente"
        if device.paused:
            return "dispositivo_pausado"
        return None

    def _recheck(self, state: OrderState) -> None:
        """Retira de vez o aviso que a leitura mais recente contradiz."""
        if state.notice is None:
            return
        reason = self._ineligible(state)
        if reason is None and state.target != _target(state.snapshot):
            reason = "destino_mudou"
        if reason is not None:
            self.devices.withdraw(state.notice, reason)

    def may_send(self, device: Device, notice: Notice) -> bool:
        """Última conferência antes de o aviso sair, só com o que está em memória.

        Com um evento na fila ou sem uma leitura que confirme o último, o aviso espera: o evento
        não diz quais itens mudaram, e uma consulta por envio gastaria o limite do Bling.
        """
        order_id = notice.context["order_id"]
        state = self._orders.get(order_id)
        return (
            state is not None
            and state.notice is notice
            and state.target[0] == device.seller_id
            and state.confirmed
            and order_id not in self._tasks
            and self._ineligible(state) is None
        )

    def _release(self, order_id: int) -> None:
        """Acorda o canal que pode ter retido o aviso deste pedido."""
        state = self._orders.get(order_id)
        if state is not None and state.notice is not None:
            device = self.devices.for_seller(state.target[0])
            if device is not None:
                device.changed.set()

    def _evaluate(self, order_id: int, state: OrderState, record: Received, read_at: float) -> None:
        settings, snapshot = self.settings, record.snapshot
        opportunity = self._has_opportunity(snapshot)
        decided_at = self.clock.monotonic()
        record.times["decidir"] = self.metrics.add("decidir", decided_at - read_at)
        if not opportunity:
            record.reason = record.reason or "sem_oportunidade"
            return
        self.metrics.counters["oportunidades"] += 1
        reason = self._suppression(order_id, state, record)
        if reason is not None:
            record.reason = reason
            self.metrics.suppressed[reason] += 1
            return

        device = self.devices.for_seller(snapshot.seller_id)
        notice = Notice(
            title=TITLE,
            message=settings.suggestion_text,
            created_at=decided_at,
            expires_at=min(decided_at + settings.notice_ttl_seconds, self.ends_at),
            context={"record": record, "decided_at": decided_at, "order_id": order_id},
        )
        state.notice, state.target, record.notice = notice, _target(snapshot), notice
        record.result = "aviso_criado"
        self.metrics.counters["avisos_criados"] += 1
        self.devices.push(device, notice)

    def _suppression(self, order_id: int, state: OrderState, record: Received) -> str | None:
        """Motivo para não avisar. Na dúvida sobre o destino, ninguém recebe."""
        if state.notice is not None and not self._undelivered(state.notice):
            return "ja_avisado"
        if self._outdated_by_queue(order_id, record.snapshot):
            return "evento_mais_novo_na_fila"
        if record.reason == "detalhe_divergente":
            return record.reason  # o vendedor ou a situação lidos podem ser os antigos
        age = (self.clock.now() - record.event.sent_at).total_seconds()
        if age > self.settings.notice_ttl_seconds:
            return "evento_atrasado"
        reason = self._ineligible(state)
        if reason is not None:
            return reason
        device = self.devices.for_seller(record.snapshot.seller_id)
        if record.latest <= max(self._after_event, device.after_event):
            return "evento_anterior_a_ativacao"
        return None

    def _undelivered(self, notice: Notice) -> bool:
        """Um aviso que não saiu não conta como dado: o pedido ainda pode ser avisado."""
        return notice.status in ("cancelado", "expirado") or (
            notice.status == "pendente" and notice.expires_at <= self.clock.monotonic()
        )

    def _outdated_by_queue(self, order_id: int, snapshot: Snapshot) -> bool:
        """Um evento na fila já diz que a venda foi excluída, encerrada ou é de outro vendedor ou loja?"""
        for event in (record.event for record in self._pending.get(order_id, [])):
            name = self.statuses.get(event.status_id)
            if event.action == "deleted" or (name and normalize(name) not in self._active_names):
                return True
            if (event.seller_id, event.store_id) != (snapshot.seller_id, snapshot.store_id):
                return True
        return False

    # --- entrega e recibos -----------------------------------------------------------

    def sent(self, notice: Notice) -> None:
        now = self.clock.monotonic()
        resent = notice.sent_at is not None
        self.metrics.counters["avisos_reenviados" if resent else "avisos_enviados"] += 1
        if resent:
            return
        notice.status, notice.sent_at = "enviado", now
        record: Received = notice.context["record"]
        record.result = "aviso_enviado"
        record.times["enviar"] = self.metrics.add("enviar", now - notice.context["decided_at"])
        record.times["receptor"] = self.metrics.add("receptor", now - record.oldest.received)

    def receipt(self, notice: Notice, outcome: str, received_at: datetime, shown_ms: float | None) -> bool:
        """Resultado informado pela página. `received_at` já vem no relógio do servidor (estimado)."""
        if notice.status != "enviado":
            return False  # recibo repetido
        now, now_wall = self.clock.monotonic(), self.clock.now()
        notice.status = outcome
        self.metrics.counters[OUTCOMES[outcome]] += 1
        if notice.withdrawn:
            self.metrics.counters["recibos_de_avisos_ja_invalidos"] += 1  # chegou à página mesmo assim
        record: Received = notice.context["record"]
        record.result = f"aviso_{outcome}"
        times = record.times
        times["ida_e_volta"] = self.metrics.add("ida_e_volta", now - notice.sent_at)
        sent_wall = now_wall.timestamp() - (now - notice.sent_at)
        times["ate_navegador"] = self.metrics.add("ate_navegador", received_at.timestamp() - sent_wall)
        if outcome == "exibido" and shown_ms is not None:
            times["exibir"] = self.metrics.add("exibir", shown_ms / 1000)
            shown_at = received_at.timestamp() + shown_ms / 1000
            event_at = record.oldest.event.sent_at.timestamp()
            times["total_estimado"] = self.metrics.add("total_estimado", shown_at - event_at)
            if record.mark is not None:
                times["total_desde_acao"] = self.metrics.add("total_desde_acao", shown_at - record.mark.at.timestamp())
        return True

    def rate(self, notice: Notice, correct: bool) -> None:
        if notice.rating is None:
            notice.rating = correct
            self.metrics.counters["avaliados_corretos" if correct else "avaliados_incorretos"] += 1

    # --- visão para o painel -----------------------------------------------------------

    def describe(self, record: Received, *, codes: bool) -> dict[str, Any]:
        """Uma linha da linha do tempo. Só o painel local vê códigos de produto (`codes`)."""

        def change(item: Change) -> dict[str, str | None]:
            before, after = item.before, item.after
            if item.kind in _LINKS:
                prefix = _LINKS[item.kind]
                before, after = (v and self.names.of(prefix, v) for v in (before, after))
            elif item.kind == "situacao":
                before, after = (v and self.statuses.get(int(v), "situação desconhecida") for v in (before, after))
            code = item.code if codes or item.code is None else self.names.of("prod", item.code)
            return {"tipo": item.kind, "produto": code, "de": before, "para": after}

        def alias(prefix: str, value: int | None) -> str | None:
            return self.names.of(prefix, value) if value is not None else None

        event, snapshot = record.event, record.snapshot
        return {
            "numero": record.number,
            "pedido": self.names.of("ped", event.order_id),
            "acao": event.action,
            "horario_do_evento": event.sent_at.isoformat(),
            "recebido_em": record.received_at.isoformat(timespec="milliseconds"),
            "marca": record.mark.label if record.mark else None,
            "resultado": record.result,
            "motivo": record.reason or (record.notice and record.notice.withdrawn),
            "situacao": record.status_name,
            "atividade": record.activity,
            "vendedor_no_evento": alias("vend", event.seller_id),
            "vendedor_no_detalhe": alias("vend", snapshot and snapshot.seller_id),
            "loja": alias("loja", (snapshot and snapshot.store_id) or event.store_id),
            "unidade": alias("unid", snapshot and snapshot.unit_id),
            "numero_de_loja_virtual": snapshot.from_store_channel if snapshot else None,
            "itens_no_detalhe": len(snapshot.products) if snapshot else None,
            "mudancas": [change(item) for item in record.changes],
            "requisicoes": record.queries,
            "tempos_ms": record.times,
        }

    def summary(self) -> dict[str, Any]:
        """Consumo, com as médias por pedido que orientam o custo."""
        orders = len(self._orders)
        accepted, details = self.metrics.counters["aceitos"], self.metrics.counters["requisicoes_de_detalhe"]
        minutes = self.metrics.report()["minutos"]
        return {
            "pedidos_observados": orders,
            "eventos_por_pedido": round(accepted / orders, 2) if orders else None,
            "requisicoes_ao_bling": self.reader.requests,  # com a preparação e as novas tentativas
            "requisicoes_por_pedido": round(details / orders, 2) if orders else None,
            "eventos_por_minuto": round(accepted / minutes, 1) if minutes else None,
            "eventos_na_fila": sum(map(len, self._pending.values())),
            "eventos_guardados": len(self.timeline),
            "ids_guardados": len(self._event_ids),
            "gravado_em_disco_bytes": 0,
        }


def _target(snapshot: Snapshot) -> tuple[int | None, ...]:
    return snapshot.seller_id, snapshot.store_id, snapshot.unit_id


_LINKS = {"vendedor": "vend", "loja": "loja", "unidade": "unid"}
