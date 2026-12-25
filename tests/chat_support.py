"""O modelo de linguagem simulado que os testes do chat e do total compartilham. Nenhuma chamada paga."""

import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import httpx2
from bling_support import PROVIDER_TEXT, SalesOrdersTestCase

from app import chat_model
from app.assistant.ledger import Spending
from app.config import ModelSettings

API_KEY = "chave-ficticia"
MODEL = "gpt-6-luna"  # precisa estar no catálogo; a chave é fictícia, e o transporte, simulado
QUESTION = "Quais pedidos foram registrados entre 1 e 7 de dezembro de 2026?"
ARGUMENTS = {"data_inicial": "2026-12-01", "data_final": "2026-12-07", "pagina": None, "limite": None}


def function_call(arguments: object, name: str = chat_model.LIST_ORDERS) -> dict:
    text = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": name, "arguments": text}


def model_text(text: str) -> dict:
    return {
        "type": "message",
        "id": "msg_1",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }


class FakeModel:
    """Endpoint /v1/responses da OpenAI, no transporte HTTP do SDK."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.output: list[dict] = [function_call(ARGUMENTS)]
        self.status = "completed"
        self.http_status = 200
        self.error: Exception | None = None

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(json.loads(request.content))
        if self.error:
            raise self.error
        if self.http_status != 200:
            return httpx2.Response(
                self.http_status,
                headers={"x-should-retry": "false"},
                json={"error": {"message": f"{PROVIDER_TEXT} {API_KEY}", "type": "erro", "code": None}},
            )
        return httpx2.Response(
            200,
            json={
                "id": "resp_1",
                "object": "response",
                "created_at": 0,
                "model": MODEL,
                "status": self.status,
                "output": self.output,
                "parallel_tool_calls": False,
                "tool_choice": "auto",
                "tools": [],
                "usage": {
                    "input_tokens": 900,
                    "input_tokens_details": {"cached_tokens": 0},
                    "output_tokens": 40,
                    "output_tokens_details": {"reasoning_tokens": 0},
                    "total_tokens": 940,
                },
            },
        )


class ChatTestCase(SalesOrdersTestCase):
    """Sem banco: a reserva sempre é concedida, e `self.spent` guarda como cada chamada terminou."""

    @asynccontextmanager
    async def spending(self, _database, _who, _feature, _origin, model, amount, _seconds, _still, _attempt=None):
        self.amounts.append(amount)
        spent = Spending(model)
        self.spent.append(spent)
        yield spent

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.model, self.amounts, self.spent = FakeModel(), [], []
        budget = patch("app.routers.chat.spending", self.spending)
        budget.start()
        self.addCleanup(budget.stop)
        settings = ModelSettings(_env_file=None, openai_api_key=API_KEY, openai_model=MODEL)
        self.fence = AsyncMock()
        self.fence.deliver.return_value = True
        fence = patch("app.routers.chat.raise_fence", AsyncMock(return_value=self.fence))
        fence.start()
        self.addCleanup(fence.stop)
        for target, value in (
            ("_http_transport", httpx2.MockTransport(self.model.handle)),
            ("load_model_settings", lambda: settings),
        ):
            patcher = patch.object(chat_model, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def ask(self, message: str = QUESTION):
        return await self.http.post("/chat", json={"mensagem": message})

    async def answer(self, message: str = QUESTION, **arguments: object) -> dict:
        self.model.output = [function_call({**ARGUMENTS, **arguments})]
        response = await self.ask(message)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()
