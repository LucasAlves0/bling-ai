"""Três aplicações HTTP no mesmo processo, uma por público.

- receptor: a única que pode ser exposta. Só o webhook e um health check sem dados.
- painel: diagnóstico e controle, para quem opera o experimento, só nesta máquina.
- dispositivo: página do vendedor. Recebe avisos, nunca dados de pedidos.
"""

import asyncio
import json
import mimetypes
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Literal

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.http_security import install_http_security
from experiments.pos_monitoring.bling_api import BlingReader, ReadFailed
from experiments.pos_monitoring.config import ROOT, PosSettings
from experiments.pos_monitoring.devices import Device, DeviceRegistry, Notice, PairingRefused
from experiments.pos_monitoring.metrics import Clock, Metrics
from experiments.pos_monitoring.monitor import Monitor, Overloaded
from experiments.pos_monitoring.webhook import (
    SIGNATURE_HEADER,
    InvalidEvent,
    IrrelevantEvent,
    parse_company,
    parse_event,
    signature_is_valid,
)

# No Windows o tipo vem do registro, e o navegador recusa um módulo com o tipo errado.
mimetypes.add_type("text/javascript", ".js")

WEBHOOK_PATH = "/webhooks/bling"
MAX_BODY_BYTES = 64 * 1024  # o maior payload documentado de pedido tem menos de 1 KB
BODY_TIMEOUT_SECONDS = 3  # o Bling desiste em 5
COOKIE = "pos_device"
STATIC = ROOT / "static"
_PAGE_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "Cache-Control": "no-cache",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


@dataclass
class Runtime:
    """Tudo o que as três aplicações compartilham. O estado vive e morre com o processo."""

    settings: PosSettings
    clock: Clock
    metrics: Metrics
    reader: BlingReader
    devices: DeviceRegistry
    monitor: Monitor


def build_runtime(
    settings: PosSettings, transport: httpx.AsyncBaseTransport | None = None, clock: Clock | None = None
) -> Runtime:
    clock = clock or Clock()
    metrics, reader = Metrics(), BlingReader(settings, transport)
    devices = DeviceRegistry(clock, settings.experiment_hours * 3600, metrics.counters)
    return Runtime(settings, clock, metrics, reader, devices, Monitor(settings, reader, devices, metrics, clock))


# --- receptor ------------------------------------------------------------------------


async def _read_limited(request: Request) -> bytes:
    """Bytes exatos do corpo, sem confiar no Content-Length."""
    body = bytearray()
    try:
        async with asyncio.timeout(BODY_TIMEOUT_SECONDS):
            async for chunk in request.stream():
                body += chunk
                if len(body) > MAX_BODY_BYTES:
                    raise HTTPException(status_code=413)
    except TimeoutError:
        raise HTTPException(status_code=408) from None
    return bytes(body)


def create_receiver(runtime: Runtime) -> FastAPI:
    app = FastAPI(title="Receptor do PDV", docs_url=None, redoc_url=None, openapi_url=None)
    metrics, monitor = runtime.metrics, runtime.monitor
    secret = runtime.settings.bling_client_secret.get_secret_value()

    def refuse(status_code: int, reason: str) -> HTTPException:
        metrics.rejected[reason] += 1
        return HTTPException(status_code=status_code)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "OK"}

    @app.post(WEBHOOK_PATH)
    async def webhook(request: Request) -> dict[str, str]:
        received, received_at = runtime.clock.monotonic(), runtime.clock.now()
        metrics.counters["recebidos"] += 1
        try:
            body = await _read_limited(request)
        except HTTPException as exc:
            metrics.rejected["corpo_grande" if exc.status_code == 413 else "corpo_lento"] += 1
            raise
        if not signature_is_valid(body, request.headers.get(SIGNATURE_HEADER), secret):
            raise refuse(401, "assinatura")
        if monitor.finished:
            metrics.counters["ignorados_apos_o_fim"] += 1
            return {"status": "ignorado"}
        try:
            message, company = parse_company(body)
            if monitor.company_id is None:
                # Sem saber a empresa esperada, o Bling deve tentar de novo mais tarde.
                raise refuse(503, "empresa_ainda_desconhecida")
            if company != monitor.company_id:
                raise refuse(403, "empresa")
            event = parse_event(message)
        except InvalidEvent:
            raise refuse(400, "formato") from None
        except IrrelevantEvent:
            # Autêntico, mas de outro recurso. Um erro faria o Bling insistir e desligar o webhook.
            metrics.counters["ignorados_outro_recurso"] += 1
            return {"status": "ignorado"}
        try:
            accepted = monitor.accept(event, received_at, received)
        except Overloaded:
            raise refuse(503, "fila_cheia") from None
        return {"status": "aceito" if accepted else "duplicado"}

    return app


# --- páginas ---------------------------------------------------------------------------


def _install_page(app: FastAPI, folder: str) -> None:
    install_http_security(app)  # mesmo controle de Host e origem da aplicação principal

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        for name, value in _PAGE_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    app.mount("/shared", StaticFiles(directory=STATIC / "shared"))
    app.mount("/static", StaticFiles(directory=STATIC / folder))

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC / folder / "index.html")


class PairingRequest(BaseModel):
    vendedor: str = Field(max_length=40)
    loja: str | None = Field(default=None, max_length=40)
    nome: str = Field(min_length=1, max_length=40)


class SwitchRequest(BaseModel):
    ligados: bool


class MarkRequest(BaseModel):
    descricao: str = Field(min_length=1, max_length=60)


def create_panel(runtime: Runtime) -> FastAPI:
    app = FastAPI(title="Painel do PDV", docs_url=None, redoc_url=None, openapi_url=None)
    _install_page(app, "panel")
    settings, monitor, devices, reader = runtime.settings, runtime.monitor, runtime.devices, runtime.reader

    def people(prefix: str, known: dict[int, str | None]) -> list[dict[str, str | None]]:
        return [{"apelido": monitor.names.of(prefix, key), "rotulo": label} for key, label in known.items()]

    def find(prefix: str, known: dict[int, str | None], alias: str) -> int:
        for key in known:
            if monitor.names.of(prefix, key) == alias:
                return key
        raise HTTPException(status_code=404, detail="Vendedor ou loja ainda não observado.")

    @app.get("/api/estado")
    async def state(eventos: int = 50) -> dict:
        now = runtime.clock.monotonic()
        recent = list(monitor.timeline)[-max(1, min(eventos, 500)) :]
        return {
            "modo": settings.mode,
            "autorizado": reader.authorized,
            "empresa_conhecida": monitor.company_id is not None,
            "situacoes_lidas": len(monitor.statuses),
            "situacoes_ativas": settings.active_statuses,
            "avisos_ligados": monitor.notices_on,
            "regra": bool(settings.trigger_code),
            "termina_em_minutos": max(0, round((monitor.ends_at - now) / 60)),
            "portas": {"webhook": settings.webhook_port, "dispositivo": settings.device_port},
            "vendedores": people("vend", monitor.sellers),
            "lojas": people("loja", monitor.stores),
            "dispositivos": [
                {
                    "id": device.id,
                    "nome": device.label,
                    "vendedor": monitor.names.of("vend", device.seller_id),
                    "loja": monitor.names.of("loja", device.store_id) if device.store_id else None,
                    "conectado": device.connected,
                    "pausado": device.paused,
                    "permissao": device.permission,
                    "termina_em_minutos": max(0, round((device.expires_at - now) / 60)),
                }
                for device in devices.active()
            ],
            "consumo": monitor.summary(),
            "metricas": runtime.metrics.report(),
            "eventos": [monitor.describe(record, codes=True) for record in reversed(recent)],
        }

    @app.get("/api/relatorio")
    async def report() -> Response:
        """Para guardar ou compartilhar: apelidos no lugar de códigos, e nenhum rótulo digitado."""
        content = {
            "gerado_em": runtime.clock.now().isoformat(timespec="seconds"),
            "modo": settings.mode,
            "consumo": monitor.summary(),
            "metricas": runtime.metrics.report(),
            "eventos": [{**monitor.describe(r, codes=False), "marca": bool(r.mark)} for r in monitor.timeline],
        }
        return Response(
            json.dumps(content, ensure_ascii=False, indent=2),
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="relatorio-pdv.json"'},
        )

    @app.post("/api/pareamentos", status_code=201)
    async def pair(body: PairingRequest) -> dict[str, str]:
        seller = find("vend", monitor.sellers, body.vendedor)
        store = find("loja", monitor.stores, body.loja) if body.loja else None
        return {"codigo": devices.create_code(seller, store, body.nome)}

    @app.delete("/api/dispositivos/{device_id}", status_code=204)
    async def revoke(device_id: str) -> None:
        if not devices.revoke(device_id):
            raise HTTPException(status_code=404, detail="Dispositivo não encontrado.")

    @app.post("/api/avisos")
    async def switch(body: SwitchRequest) -> dict[str, bool]:
        monitor.switch(body.ligados)
        return {"avisos_ligados": monitor.notices_on}

    @app.post("/api/marcas", status_code=201)
    async def mark(body: MarkRequest) -> dict[str, str]:
        monitor.mark(body.descricao)
        return {"marcado_em": runtime.clock.now().isoformat(timespec="milliseconds")}

    @app.post("/api/limpeza", status_code=204)
    async def clear() -> None:
        await monitor.clear()

    @app.post("/api/bling/autorizacao")
    async def authorize() -> dict[str, str]:
        if settings.mode != "real":
            raise HTTPException(status_code=409, detail="A autorização só existe no modo real.")
        return {"url": reader.authorization_url()}

    @app.get("/oauth/callback")
    async def callback(code: str = "", state: str = "") -> dict[str, str]:
        # Os valores recebidos nunca voltam na resposta; o log de acesso corta a query string.
        try:
            if not code or not await reader.finish_authorization(code, state):
                raise HTTPException(status_code=400, detail="Retorno não corresponde à autorização iniciada no painel.")
            await monitor.prepare()
        except ReadFailed as exc:
            raise HTTPException(status_code=502, detail=f"O Bling não concluiu a preparação ({exc.reason}).") from None
        return {"status": "autorizado", "mensagem": "Pode fechar esta aba e voltar ao painel."}

    return app


# --- dispositivo -------------------------------------------------------------------------


class CodeRequest(BaseModel):
    codigo: str = Field(max_length=32)


class ReceiptRequest(BaseModel):
    id: str = Field(max_length=32)
    resultado: Literal["exibido", "solicitado", "negado", "indisponivel", "falho"]
    recebido_em_ms: float = Field(ge=1e12, le=1e13)  # relógio do dispositivo, em milissegundos desde 1970
    diferenca_ms: float = Field(ge=-1e11, le=1e11)  # relógio do servidor menos o do dispositivo
    exibicao_ms: float | None = Field(default=None, ge=0, le=60_000)


class RatingRequest(BaseModel):
    id: str = Field(max_length=32)
    correto: bool


class DeviceSettings(BaseModel):
    pausado: bool | None = None
    permissao: Literal["default", "granted", "denied", "indisponivel"] | None = None


def _sse(event: str, data: dict, event_id: str | None = None) -> str:
    identity = f"id: {event_id}\n" if event_id else ""
    return f"event: {event}\n{identity}data: {json.dumps(data, ensure_ascii=False)}\n\n"


def create_device_app(runtime: Runtime) -> FastAPI:
    app = FastAPI(title="Dispositivo do PDV", docs_url=None, redoc_url=None, openapi_url=None)
    _install_page(app, "device")
    devices, monitor = runtime.devices, runtime.monitor

    def current(request: Request) -> Device:
        device = devices.authenticate(request.cookies.get(COOKIE))
        if device is None:
            raise HTTPException(status_code=401, detail="Este dispositivo não está pareado.")
        return device

    Paired = Annotated[Device, Depends(current)]

    def view(device: Device) -> dict:
        remaining = device.expires_at - runtime.clock.monotonic()
        return {"nome": device.label, "pausado": device.paused, "termina_em_segundos": max(0, round(remaining))}

    def notice_of(device: Device, notice_id: str) -> Notice:
        # A busca é só entre os avisos deste dispositivo: não há como agir sobre os de outro.
        notice = device.notices.get(notice_id)
        if notice is None:
            raise HTTPException(status_code=404, detail="Aviso não encontrado.")
        return notice

    @app.post("/api/pareamento")
    async def pair(body: CodeRequest, request: Request, response: Response) -> dict:
        previous = devices.authenticate(request.cookies.get(COOKIE))
        try:
            device, token = devices.redeem(body.codigo)
        except PairingRefused:
            raise HTTPException(status_code=403, detail="Código inválido, vencido ou já usado.") from None
        if previous is not None:
            devices.end(previous, "encerrado")  # um navegador recebe os avisos de um só vendedor
        max_age = int(device.expires_at - runtime.clock.monotonic())
        response.set_cookie(COOKIE, token, max_age=max_age, httponly=True, samesite="strict", path="/api")
        return view(device)

    @app.get("/api/sessao")
    async def session(device: Paired) -> dict:
        return view(device)

    @app.delete("/api/sessao", status_code=204)
    async def leave(device: Paired) -> None:
        devices.end(device, "encerrado")

    @app.patch("/api/sessao")
    async def change(body: DeviceSettings, device: Paired) -> dict:
        if body.pausado is not None:
            devices.pause(device, body.pausado)
        if body.permissao is not None:
            device.permission = body.permissao
        return view(device)

    @app.get("/api/relogio")
    async def clock(_: Paired) -> dict[str, float]:
        return {"agora_ms": runtime.clock.now().timestamp() * 1000}

    @app.get("/api/avisos")
    async def notices(device: Paired) -> StreamingResponse:
        async def events() -> AsyncIterator[str]:
            yield "retry: 2000\n\n"
            async for kind, value in devices.stream(device):
                if kind == "aviso":
                    remaining = value.expires_at - runtime.clock.monotonic()
                    data = {"titulo": value.title, "mensagem": value.message, "vale_por_ms": round(remaining * 1000)}
                    monitor.sent(value)
                    yield _sse("aviso", {"id": value.id, **data}, value.id)
                elif kind == "pulso":
                    yield ": pulso\n\n"
                else:
                    yield _sse(kind, {"motivo": value})

        return StreamingResponse(
            events(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
        )

    @app.post("/api/recibos", status_code=204)
    async def receipt(body: ReceiptRequest, device: Paired) -> None:
        received_at = datetime.fromtimestamp((body.recebido_em_ms + body.diferenca_ms) / 1000, UTC)
        monitor.receipt(notice_of(device, body.id), body.resultado, received_at, body.exibicao_ms)

    @app.post("/api/avaliacoes", status_code=204)
    async def rate(body: RatingRequest, device: Paired) -> None:
        monitor.rate(notice_of(device, body.id), body.correto)

    return app
