"""Bling fictício: responde ao detalhe do pedido e envia webhooks assinados.

O receptor, a assinatura, o cliente REST e a entrega ao navegador são os reais; só o Bling é
trocado. O formato segue a documentação oficial. São **hipóteses**, ainda não observadas:
um evento por alteração feita no caixa, o momento em que o vendedor aparece e os tempos.
"""

import asyncio
import json
import secrets
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from experiments.pos_monitoring.apps import WEBHOOK_PATH
from experiments.pos_monitoring.config import SIMULATED_SUGGESTION, SIMULATED_TRIGGER
from experiments.pos_monitoring.webhook import SIGNATURE_HEADER, sign

COMPANY = "empresa-ficticia-0001"
STORE_A, STORE_B = 99_000_007_001, 99_000_007_002  # longos como os reais, para uma busca não achar outro número
FIRST_SELLER = 99_000_000_501
OPEN, DONE, CANCELED = 61, 62, 63
STATUS_NAMES = {OPEN: "Em aberto", DONE: "Atendido", CANCELED: "Cancelado"}
OTHER_PRODUCT = "00030-FICT"
# Presentes no contrato real; servem para provar que não saem do leitor.
PERSONAL_DATA = "Cliente Fictício da Silva"

Order = dict[str, Any]


class FakeBling:
    """Conta fictícia, com os limites e as falhas documentadas."""

    def __init__(self, latency: float = 0.12) -> None:
        self.orders: dict[int, Order] = {}
        self.latency = latency
        self.company = COMPANY
        self.failures = 0  # próximas respostas com erro 503
        self.stale: dict[int, tuple[Order, int]] = {}  # versão antiga e quantas leituras ainda a mostram
        self.calls: list[str] = []
        self.enforce_limit = True
        self.limited = 0
        self._recent: deque[float] = deque()

    def transport(self) -> httpx.ASGITransport:
        return httpx.ASGITransport(app=self.app())

    def app(self) -> FastAPI:
        app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

        @app.middleware("http")
        async def behave(request, call_next):
            self.calls.append(f"{request.method} {request.url.path}")
            now = asyncio.get_running_loop().time()
            while self._recent and self._recent[0] <= now - 1:
                self._recent.popleft()
            if self.enforce_limit and len(self._recent) >= 3:
                self.limited += 1
                return JSONResponse({"error": {"type": "TOO_MANY_REQUESTS", "period": "second"}}, status_code=429)
            self._recent.append(now)
            await asyncio.sleep(self.latency)
            if self.failures:
                self.failures -= 1
                return JSONResponse({"error": {"description": PERSONAL_DATA}}, status_code=503)
            return await call_next(request)

        @app.get("/Api/v3/pedidos/vendas/{order_id}")
        async def order(order_id: int):
            old, remaining = self.stale.get(order_id, (None, 0))
            if remaining:
                self.stale[order_id] = (old, remaining - 1)
                return {"data": old}
            if order_id not in self.orders:
                return JSONResponse({"error": {"type": "RESOURCE_NOT_FOUND"}}, status_code=404)
            return {"data": self.orders[order_id]}

        @app.get("/Api/v3/situacoes/modulos")
        async def modules():
            return {
                "data": [{"id": 30, "nome": "Compras"}, {"id": 40, "nome": "Vendas", "descricao": "Pedidos de Venda"}]
            }

        @app.get("/Api/v3/situacoes/modulos/{module_id}")
        async def statuses(module_id: int):
            return {"data": [{"id": key, "nome": name, "cor": "#000000"} for key, name in STATUS_NAMES.items()]}

        @app.get("/Api/v3/empresas/me/dados-basicos")
        async def company():
            return {
                "data": {"id": self.company, "nome": PERSONAL_DATA, "cnpj": "00000000000000", "email": "x@exemplo.test"}
            }

        return app


class Sale:
    """Uma venda no caixa fictício. Cada ação muda o pedido e envia o evento correspondente."""

    def __init__(self, simulator: "Simulator", seller: int | None, store: int = STORE_A) -> None:
        self._simulator = simulator
        self.id = 90_000_000 + secrets.randbelow(9_000_000)
        self.order: Order = {
            "id": self.id,
            "numero": self.id % 1000,
            "numeroLoja": "",
            "data": datetime.now(UTC).date().isoformat(),
            "total": 0,
            "situacao": {"id": OPEN, "valor": 0},
            "loja": {"id": store, "unidadeNegocio": {"id": store + 1000}},
            "vendedor": {"id": seller or 0},
            "contato": {"id": 1, "nome": PERSONAL_DATA, "numeroDocumento": "00000000000"},
            "observacoes": PERSONAL_DATA,
            "desconto": {"valor": 0, "unidade": "REAL"},
            "itens": [],
        }
        self._sent = 0

    def _save(self) -> None:
        self.order["total"] = round(sum(i["quantidade"] * i["valor"] for i in self.order["itens"]), 2)
        self._simulator.bling.orders[self.id] = json.loads(json.dumps(self.order))

    def message(self, action: str | None = None, **changes: Any) -> dict[str, Any]:
        """Envelope documentado. Pedido, vendedor, loja, situação e total; nunca os itens."""
        action = action or ("updated" if self._sent else "created")
        self._sent += 1
        keys = ("id", "data", "numero", "numeroLoja", "total", "situacao")
        data = {key: self.order[key] for key in keys} | {
            "contato": {"id": 1},
            "vendedor": dict(self.order["vendedor"]),
            "loja": {"id": self.order["loja"]["id"]},
        }
        return {
            "eventId": str(uuid.uuid4()),
            "date": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "version": "v1",
            "event": f"order.{action}",
            "companyId": COMPANY,
            "data": {"id": self.id} if action == "deleted" else data,
            **changes,
        }

    async def _changed(self, notify: bool) -> dict[str, Any]:
        self._save()
        message = self.message()
        if notify:
            await self._simulator.send(message)
        return message

    async def set(self, code: str, quantity: float, price: float = 25.5, *, notify: bool = True) -> dict[str, Any]:
        """Inclui, altera a quantidade ou, com zero, remove. As linhas ganham IDs novos ao salvar."""
        items = [item for item in self.order["itens"] if item["codigo"] != code]
        if quantity:
            product = {"id": int(code[:5])}
            items.append({"codigo": code, "produto": product, "quantidade": quantity, "valor": price, "desconto": 0})
        self.order["itens"] = [{**item, "id": secrets.randbelow(10**9)} for item in items]
        return await self._changed(notify)

    async def status(self, status_id: int) -> dict[str, Any]:
        self.order["situacao"] = {"id": status_id, "valor": status_id - OPEN}
        return await self._changed(True)

    async def seller(self, seller: int) -> dict[str, Any]:
        self.order["vendedor"] = {"id": seller}
        return await self._changed(True)

    async def store(self, store: int) -> dict[str, Any]:
        self.order["loja"] = {"id": store, "unidadeNegocio": {"id": store + 1000}}
        return await self._changed(True)

    async def discount(self, amount: float) -> dict[str, Any]:
        self.order["desconto"] = {"valor": amount, "unidade": "REAL"}
        return await self._changed(True)

    async def delete(self) -> dict[str, Any]:
        self._simulator.bling.orders.pop(self.id, None)
        message = self.message("deleted")
        await self._simulator.send(message)
        return message

    def delay_detail(self, reads: int) -> None:
        """As próximas leituras ainda mostram o pedido como ele está agora."""
        self._simulator.bling.stale[self.id] = (json.loads(json.dumps(self.order)), reads)


class Simulator:
    def __init__(self, bling: FakeBling, secret: str, receiver: httpx.AsyncClient, step: float = 1.0) -> None:
        self.bling = bling
        self.secret = secret
        self.receiver = receiver
        self.step = step  # segundos entre as ações de uma venda

    async def send(self, message: dict[str, Any], *, secret: str | None = None, body: bytes | None = None) -> int:
        original = json.dumps(message).encode()
        signature = sign(original, secret or self.secret)
        response = await self.receiver.post(
            WEBHOOK_PATH,
            content=body if body is not None else original,
            headers={SIGNATURE_HEADER: signature, "Content-Type": "application/json"},
        )
        return response.status_code

    async def pause(self, factor: float = 1.0) -> None:
        await asyncio.sleep(self.step * factor)

    async def run(self, name: str) -> None:
        await SCENARIOS[name].play(self)

    def sale(self, seller: int | None = FIRST_SELLER, store: int = STORE_A) -> Sale:
        return Sale(self, seller, store)


@dataclass(frozen=True)
class Scenario:
    title: str
    expected: str
    play: Callable[[Simulator], Awaitable[None]]


SELLER_A, SELLER_B = FIRST_SELLER, FIRST_SELLER + 1


async def _lifecycle(sim: Simulator) -> None:
    sale = sim.sale()
    await sale.set(OTHER_PRODUCT, 1)
    await sim.pause()
    await sale.set(SIMULATED_TRIGGER, 1)
    await sim.pause()
    await sale.set(OTHER_PRODUCT, 3)
    await sim.pause()
    await sale.set(OTHER_PRODUCT, 0)
    await sim.pause()
    await sale.set(OTHER_PRODUCT, 1)
    await sim.pause()
    await sale.discount(5)
    await sim.pause()
    await sale.status(DONE)


async def _two_sellers(sim: Simulator) -> None:
    a, b = sim.sale(SELLER_A), sim.sale(SELLER_B)
    await asyncio.gather(a.set(SIMULATED_TRIGGER, 1), b.set(OTHER_PRODUCT, 1))
    await sim.pause()
    await asyncio.gather(a.set(OTHER_PRODUCT, 2), b.set(SIMULATED_TRIGGER, 1))


async def _several_orders(sim: Simulator) -> None:
    sales = [sim.sale() for _ in range(3)]
    for sale, code in zip(sales, (SIMULATED_TRIGGER, OTHER_PRODUCT, SIMULATED_TRIGGER), strict=True):
        await sale.set(code, 1)
        await sim.pause(0.5)


async def _late_seller(sim: Simulator) -> None:
    sale = sim.sale(None)
    await sale.set(SIMULATED_TRIGGER, 1)
    await sim.pause(2)
    await sale.seller(SELLER_A)


async def _seller_changes(sim: Simulator) -> None:
    sale = sim.sale(SELLER_A)
    await sale.set(OTHER_PRODUCT, 1)
    await sim.pause()
    await sale.seller(SELLER_B)
    await sim.pause()
    await sale.set(SIMULATED_TRIGGER, 1)


async def _duplicates(sim: Simulator) -> None:
    message = await sim.sale().set(SIMULATED_TRIGGER, 1, notify=False)
    await asyncio.gather(*(sim.send(message) for _ in range(5)))


async def _out_of_order(sim: Simulator) -> None:
    sale = sim.sale()
    first = await sale.set(OTHER_PRODUCT, 1, notify=False)
    first["date"] = (datetime.now(UTC) - timedelta(seconds=5)).isoformat(timespec="seconds")
    await sale.set(SIMULATED_TRIGGER, 1)  # a atualização chega antes da criação
    await sim.pause()
    await sim.send(first)


async def _late_event(sim: Simulator) -> None:
    message = await sim.sale().set(SIMULATED_TRIGGER, 1, notify=False)
    message["date"] = (datetime.now(UTC) - timedelta(minutes=10)).isoformat(timespec="seconds")
    await sim.send(message)


async def _forged(sim: Simulator) -> None:
    message = await sim.sale().set(SIMULATED_TRIGGER, 1, notify=False)
    await sim.send(message, secret="outro-segredo")  # noqa: S106 (valor fictício)
    await sim.send(message, body=json.dumps(message).replace("order.created", "order.updated").encode())


async def _other_company(sim: Simulator) -> None:
    message = await sim.sale().set(SIMULATED_TRIGGER, 1, notify=False)
    await sim.send({**message, "companyId": "empresa-ficticia-9999"})


async def _burst(sim: Simulator) -> None:
    sale = sim.sale()
    for quantity in range(1, 9):
        await sale.set(SIMULATED_TRIGGER, quantity)
        await sim.pause(0.05)


async def _canceled(sim: Simulator) -> None:
    sale = sim.sale()
    await sale.set(OTHER_PRODUCT, 1)
    await sim.pause()
    await sale.set(SIMULATED_TRIGGER, 1, notify=False)
    await sale.status(CANCELED)


async def _deleted(sim: Simulator) -> None:
    sale = sim.sale()
    created = await sale.set(OTHER_PRODUCT, 1)
    await sim.pause()
    await sale.delete()
    await sim.pause()
    await sim.send({**created, "eventId": str(uuid.uuid4())})  # um evento atrasado não o traz de volta


async def _stale_detail(sim: Simulator) -> None:
    sale = sim.sale()
    await sale.set(OTHER_PRODUCT, 1)
    await sim.pause()
    sale.delay_detail(1)
    await sale.set(SIMULATED_TRIGGER, 1)


async def _outage(sim: Simulator) -> None:
    sim.bling.failures = 1
    await sim.sale().set(SIMULATED_TRIGGER, 1)


async def _complement_present(sim: Simulator) -> None:
    sale = sim.sale()
    await sale.set(SIMULATED_SUGGESTION, 1)
    await sim.pause()
    await sale.set(SIMULATED_TRIGGER, 1)


async def _trigger_removed(sim: Simulator) -> None:
    sale = sim.sale()
    await sale.set(SIMULATED_TRIGGER, 1)
    await sim.pause()
    await sale.set(SIMULATED_TRIGGER, 0)


async def _complement_added(sim: Simulator) -> None:
    sale = sim.sale()
    await sale.set(SIMULATED_TRIGGER, 1)
    await sim.pause()
    await sale.set(SIMULATED_SUGGESTION, 1)


async def _slow_detail(sim: Simulator) -> None:
    """Dá tempo de alguém desligar e religar os avisos enquanto a consulta está em andamento."""
    normal, sim.bling.latency = sim.bling.latency, 8 * sim.step  # menos que o limite de 10 s do leitor
    try:
        await sim.sale().set(SIMULATED_TRIGGER, 1)
        await sim.pause(9)
    finally:
        sim.bling.latency = normal


async def _delayed_start(sim: Simulator) -> None:
    """Dá tempo de colocar outra janela em primeiro plano."""
    await sim.pause(10)
    await sim.sale().set(SIMULATED_TRIGGER, 1)


SCENARIOS = {
    "venda_completa": Scenario("Venda completa", "Um aviso ao vendedor A, ao incluir o produto X", _lifecycle),
    "dois_vendedores": Scenario("Dois vendedores ao mesmo tempo", "Um aviso para A e um para B", _two_sellers),
    "varios_pedidos": Scenario("Um vendedor, três pedidos", "Dois avisos para A", _several_orders),
    "vendedor_tardio": Scenario("Vendedor só no pagamento", "Suprimido; avisa quando A é informado", _late_seller),
    "troca_de_vendedor": Scenario("Vendedor muda de A para B", "Um aviso, só para B", _seller_changes),
    "duplicados": Scenario("Evento entregue cinco vezes", "Um aviso; quatro duplicados", _duplicates),
    "fora_de_ordem": Scenario("Criação depois da atualização", "Um aviso; o antigo é ignorado", _out_of_order),
    "evento_atrasado": Scenario("Evento de dez minutos atrás", "Nenhum aviso", _late_event),
    "assinatura_invalida": Scenario("Assinatura falsa e corpo alterado", "Dois rejeitados", _forged),
    "outra_empresa": Scenario("Empresa não autorizada", "Um rejeitado", _other_company),
    "mudancas_rapidas": Scenario("Oito mudanças de quantidade", "Um aviso; eventos agrupados", _burst),
    "cancelamento": Scenario("Cancelada logo após incluir X", "Nenhum aviso", _canceled),
    "exclusao": Scenario("Pedido excluído", "Nenhum aviso; o pedido não volta", _deleted),
    "detalhe_atrasado": Scenario("Detalhe demora a atualizar", "Um aviso, depois de reler", _stale_detail),
    "bling_indisponivel": Scenario("Erro passageiro do Bling", "Um aviso, depois de tentar de novo", _outage),
    "complemento_presente": Scenario("Y já está no pedido", "Nenhum aviso", _complement_present),
    "produto_removido": Scenario(
        "X incluído e depois removido",
        "Um aviso antes da remoção; com a página fechada, nenhum ao reabrir",
        _trigger_removed,
    ),
    "complemento_incluido": Scenario(
        "Y incluído depois do aviso", "Um aviso antes de Y; com a página fechada, nenhum ao reabrir", _complement_added
    ),
    "consulta_lenta": Scenario(
        "Consulta de 8 segundos", "Um aviso após 8 s; nenhum se os avisos forem desligados e religados", _slow_detail
    ),
    "aviso_em_dez_segundos": Scenario(
        "Aviso daqui a 10 segundos", "Um aviso, com tempo para trocar de janela", _delayed_start
    ),
}
