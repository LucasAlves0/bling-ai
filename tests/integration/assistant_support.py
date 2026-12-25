"""Uma página que lê a resposta aos poucos, e um assistente que escreve o que o teste mandar."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from unittest.mock import patch

from access_support import identity
from app_support import BASE, app
from session_support import ANA, A
from test_conversations import ConversationTestCase
from test_session_routes import Browser

from app.assistant import streaming
from app.assistant.conversations import Kind, Whole
from app.assistant.streaming import Piece
from app.http_security import SESSION_COOKIE


def approve(case, company=A, *models: str, enabled: bool = True, fallback: bool = False) -> None:
    """Deixa a empresa como se o proprietário tivesse aprovado `models`. Sem nenhum, o simulado."""
    case.query(
        "INSERT INTO assistant_settings (company_id, enabled, fallback, models, version, changed_at)"
        " VALUES (%s, %s, %s, %s, 1, now()) ON CONFLICT (company_id) DO UPDATE SET enabled = EXCLUDED.enabled,"
        " fallback = EXCLUDED.fallback, models = EXCLUDED.models, version = assistant_settings.version + 1",
        company,
        enabled,
        fallback,
        list(models or ("simulado",)),
    )


class ScriptedAssistant:
    """Escreve `script`. Uma função é aguardada, uma exceção é levantada, e o resto é enviado."""

    simulated = True
    providers = frozenset({"simulado"})

    def __init__(self) -> None:
        self.script: list = [Piece("Ol"), Piece("á!"), Whole(Kind.GENERAL, "Olá!")]
        self.calls = 0
        self.closed = 0

    async def check(self, use, who, choice) -> None: ...

    async def write(self, use, who, begun) -> AsyncIterator:
        self.calls += 1
        try:
            for step in self.script:
                if isinstance(step, Exception):
                    raise step
                if callable(step):
                    await step()
                else:
                    yield step
        finally:
            self.closed += 1


class Reading:
    """Um POST lido como o navegador lê uma transmissão: um evento por vez, e podendo ir embora no meio."""

    def __init__(self, code: str, path: str, body: dict) -> None:
        self.content = json.dumps(body).encode()
        self.received: asyncio.Queue = asyncio.Queue()
        self.gone = asyncio.Event()
        self.paused: asyncio.Event | None = None
        self.sent = False
        self.buffer = b""
        self.status = 0
        self.scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},  # como o Uvicorn se apresenta
            "http_version": "1.1",
            "method": "POST",
            "scheme": BASE.split(":")[0],
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "server": ("127.0.0.1", 8000),
            "client": ("127.0.0.1", 5000),
            "headers": [
                (b"host", BASE.split("//")[1].encode()),
                (b"origin", BASE.encode()),
                (b"sec-fetch-site", b"same-origin"),
                (b"content-type", b"application/json"),
                (b"cookie", f"{SESSION_COOKIE}={code}".encode()),
            ],
        }
        self.task = asyncio.create_task(app(self.scope, self._receive, self._send))

    async def _receive(self) -> dict:
        if not self.sent:
            self.sent = True
            return {"type": "http.request", "body": self.content, "more_body": False}
        await self.gone.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message: dict) -> None:
        if self.paused is not None:
            await self.paused.wait()
        await self.received.put(message)

    async def event(self) -> tuple[str, dict] | None:
        """O próximo evento, sem os sinais de vida; None no fim da transmissão."""
        while True:
            while b"\n\n" in self.buffer:
                block, _, self.buffer = self.buffer.partition(b"\n\n")
                if not block.startswith(b":"):
                    kind, data = block.decode().split("\n")
                    return kind.removeprefix("event: "), json.loads(data.removeprefix("data: "))
            message = await asyncio.wait_for(self.received.get(), 60)
            if message["type"] == "http.response.start":
                self.status = message["status"]
            elif not message.get("body") and not message.get("more_body"):
                return None
            else:
                self.buffer += message["body"]

    async def rest(self) -> list[tuple[str, dict]]:
        found = []
        while (event := await self.event()) is not None:
            found.append(event)
        await self.task
        return found

    async def leave(self) -> None:
        self.gone.set()
        await self.task
        await streaming.settled()


class AssistantTestCase(ConversationTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.assistant = ScriptedAssistant()
        self.replace(app.state, "assistant", self.assistant)
        self.addAsyncCleanup(streaming.settled)
        self.ana = await self.signed_in(ANA)
        self.who = identity(ANA)

    def replace(self, target, name: str, value) -> None:
        changed = patch.object(target, name, value)
        changed.start()
        self.addCleanup(changed.stop)

    async def new(self, tab: Browser | None = None) -> str:
        answer = await (tab or self.ana).post("/conversas", chave=str(uuid.uuid4()))
        self.assertEqual(answer.status_code, 200, answer.text)
        return answer.json()["id"]

    def ask(self, conversation: str, message: str = "Oi", key: uuid.UUID | None = None, tab: Browser | None = None):
        body = {"chave": str(key or uuid.uuid4()), "mensagem": message}
        return Reading((tab or self.ana).code, f"/conversas/{conversation}/perguntas", body)

    async def view(self, conversation: str, tab: Browser | None = None) -> dict:
        return (await (tab or self.ana).get(f"/conversas/{conversation}")).json()

    async def last(self, conversation: str, tab: Browser | None = None) -> dict:
        return (await self.view(conversation, tab))["perguntas"][-1]["resposta"]
