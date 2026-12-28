"""Os três adaptadores passam pelos mesmos casos. Respostas escritas à mão a partir da documentação; nenhuma rede."""

import asyncio
import json
import unittest
from collections.abc import AsyncIterator

import httpx2
from pydantic import SecretStr

from app.assistant.contracts import (
    Capability,
    Ended,
    Fault,
    Finish,
    Image,
    Message,
    Prompt,
    ProviderFailed,
    Speaker,
    TextDelta,
    ToolProposed,
    ToolSpec,
    Usage,
)
from app.assistant.providers.anthropic_messages import AnthropicProvider
from app.assistant.providers.gemini import GeminiProvider, schema_of
from app.assistant.providers.openai_responses import OpenAIProvider
from app.assistant.tools import REGISTRY

KEY = "chave-ficticia-que-nao-pode-vazar"
PRIVATE = "texto-privado-que-nao-pode-vazar"
TOOL = ToolSpec("somar", "Soma.", {"type": "object", "properties": {}, "required": [], "additionalProperties": False})
PROMPT = Prompt(
    "Regras",
    (Message(Speaker.PERSON, "Um"), Message(Speaker.ASSISTANT, "Dois"), Message(Speaker.PERSON, PRIVATE)),
    (TOOL,),
    321,
)


class Pieces(httpx2.AsyncByteStream):
    """A resposta em pedaços de um tamanho qualquer. Depois deles: fim, falha ou silêncio."""

    def __init__(self, body: bytes, size: int = 7, then: Exception | str | None = None) -> None:
        self.body, self.size, self.then = body, size, then
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for at in range(0, len(self.body), self.size):
            yield self.body[at : at + self.size]
        if self.then == "silêncio":
            await asyncio.sleep(60)
        if isinstance(self.then, Exception):
            raise self.then

    async def aclose(self) -> None:
        self.closed = True


def sse(*events: dict) -> bytes:
    lines = [f"event: {one.get('type', 'message')}\ndata: {json.dumps(one, ensure_ascii=False)}\n\n" for one in events]
    return ": comentário\n\n".join(["", *lines]).encode()


class OpenAIDialect:
    provider = OpenAIProvider
    header = ("authorization", f"Bearer {KEY}")

    def __init__(self) -> None:
        self.output: list[dict] = []

    def _response(self, status: str, **more) -> dict:
        usage = {
            "input_tokens": 50, "output_tokens": 9, "total_tokens": 59,
            "input_tokens_details": {"cached_tokens": 20, "cache_write_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 0},
        }  # fmt: skip
        return {"id": "r", "object": "response", "status": status, "output": [], "usage": usage, **more}

    def text(self, value: str) -> dict:
        return {"type": "response.output_text.delta", "delta": value, "item_id": "m", "output_index": 0}

    def tool(self, name: str, arguments: str) -> list[dict]:
        item = {"type": "function_call", "id": "f", "call_id": "c", "name": name, "arguments": arguments}
        return [{"type": "response.output_item.done", "output_index": 0, "item": item}]

    def end(self, finish: Finish) -> list[dict]:
        cut = {Finish.LENGTH: "max_output_tokens"}.get(finish)
        if cut:
            details = {"incomplete_details": {"reason": cut}}
            return [{"type": "response.incomplete", "response": self._response("incomplete", **details)}]
        declined = [{"type": "response.refusal.delta", "delta": PRIVATE}] if finish is Finish.REFUSED else []
        return [*declined, {"type": "response.completed", "response": self._response("completed")}]

    def failure(self) -> dict:
        error = {"code": "rate_limit_exceeded", "message": PRIVATE}
        return {"type": "response.failed", "response": self._response("failed", error=error)}

    unknown = {"type": "response.algo_novo", "valor": 1}
    odd = {"type": "response.incomplete", "response": {"id": "r", "incomplete_details": {"reason": "steered"}}}


class AnthropicDialect:
    provider = AnthropicProvider
    header = ("x-api-key", KEY)

    def start(self) -> dict:
        usage = {"input_tokens": 25, "cache_read_input_tokens": 20, "cache_creation_input_tokens": 5}
        return {"type": "message_start", "message": {"usage": {**usage, "output_tokens": 1}}}

    def text(self, value: str) -> dict:
        return {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": value}}

    def tool(self, name: str, arguments: str) -> list[dict]:
        half = len(arguments) // 2
        block = {"type": "tool_use", "id": "t", "name": name, "input": {}}
        return [
            {"type": "content_block_start", "index": 1, "content_block": block},
            *(
                {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": part}}
                for part in (arguments[:half], arguments[half:])
            ),
        ]

    def end(self, finish: Finish) -> list[dict]:
        reasons = {Finish.TOOL: "tool_use", Finish.LENGTH: "max_tokens", Finish.REFUSED: "refusal"}
        reason = {"stop_reason": reasons.get(finish, "end_turn")}
        return [{"type": "message_delta", "delta": reason, "usage": {"output_tokens": 9}}, {"type": "message_stop"}]

    def failure(self) -> dict:
        return {"type": "error", "error": {"type": "rate_limit_error", "message": PRIVATE}}

    unknown = {"type": "content_block_start", "index": 9, "content_block": {"type": "algo_novo"}}
    odd = {"type": "message_delta", "delta": {"stop_reason": "schema_enforcement_failed"}, "usage": {}}


class GeminiDialect:
    provider = GeminiProvider
    header = ("x-goog-api-key", KEY)
    # A saída inclui o raciocínio: 59 no total, 50 de entrada.
    counted = {
        "promptTokenCount": 50, "candidatesTokenCount": 6, "thoughtsTokenCount": 3, "cachedContentTokenCount": 20,
        "totalTokenCount": 59,
    }  # fmt: skip

    def _chunk(self, *parts: dict, **more) -> dict:
        return {"candidates": [{"content": {"role": "model", "parts": list(parts)}, **more}], "responseId": "r"}

    def text(self, value: str) -> dict:
        return self._chunk({"text": PRIVATE, "thought": True}, {"text": value})

    def tool(self, name: str, arguments: str) -> list[dict]:
        try:
            found = json.loads(arguments)
        except ValueError:  # aqui os argumentos chegam como um objeto: o quebrado é um que não é
            found = "quebrado"
        return [self._chunk({"functionCall": {"name": name, "args": found}, "thoughtSignature": "x"})]

    def end(self, finish: Finish) -> list[dict]:
        reason = {Finish.LENGTH: "MAX_TOKENS", Finish.REFUSED: "SAFETY"}.get(finish, "STOP")
        return [{**self._chunk({"text": ""}, finishReason=reason), "usageMetadata": self.counted}]

    def failure(self) -> dict:
        return {"error": {"code": 429, "message": PRIVATE, "status": "RESOURCE_EXHAUSTED"}}

    unknown = {"algoNovo": 1}
    odd = {"candidates": [{"finishReason": "MALFORMED_FUNCTION_CALL"}]}


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    dialects = (OpenAIDialect, AnthropicDialect, GeminiDialect)

    def each(self):
        for dialect in self.dialects:
            with self.subTest(dialect.__name__):
                yield dialect()

    async def run_on(self, dialect, *events, size=7, then=None, status=200, seconds=5.0, prompt=PROMPT, answer=None):
        start = [dialect.start()] if hasattr(dialect, "start") else []
        self.body = Pieces(sse(*start, *events) if status == 200 else PRIVATE.encode(), size, then)
        self.requests: list[httpx2.Request] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            self.requests.append(request)
            if answer:
                raise answer
            return httpx2.Response(status, headers={"content-type": "text/event-stream"}, stream=self.body)

        provider = dialect.provider(SecretStr(KEY), httpx2.MockTransport(respond))
        return [event async for event in provider.stream("modelo", prompt, seconds=seconds)]

    async def fails(self, dialect, *events, **how) -> ProviderFailed:
        with self.assertRaises(ProviderFailed) as raised, self.assertNoLogs(level="WARNING"):
            await self.run_on(dialect, *events, **how)
        said = f"{raised.exception!r} {raised.exception.__cause__!r}"
        self.assertNotIn(PRIVATE, said)
        self.assertNotIn(KEY, said)
        self.assertLessEqual(len(self.requests), 1)  # ninguém repete sozinho
        return raised.exception

    async def test_text_arrives_the_same_however_it_is_cut(self):
        for dialect in self.each():
            for size in (1, 5, 10_000):
                said = (dialect.text("São "), dialect.unknown, dialect.text("Paulo"))
                events = await self.run_on(dialect, *said, *dialect.end(Finish.COMPLETE), size=size)
                usage = Usage(50, 9, 20)  # os provedores contam a entrada de um jeito; o contrato, de um só
                self.assertEqual(events, [TextDelta("São "), TextDelta("Paulo"), Ended(Finish.COMPLETE, usage)])

    async def test_a_proposal_is_whole_or_does_not_exist(self):
        for dialect in self.each():
            events = await self.run_on(dialect, *dialect.tool("somar", '{"a": "ã"}'), *dialect.end(Finish.TOOL))
            self.assertEqual(events[0], ToolProposed("somar", {"a": "ã"}))
            self.assertEqual(events[-1].finish, Finish.TOOL)
            for broken in ('{"a": ', "[1]"):
                failed = await self.fails(dialect, *dialect.tool("somar", broken), *dialect.end(Finish.TOOL))
                self.assertEqual(failed.fault, Fault.FORMAT)
            cut = await self.run_on(dialect, *dialect.tool("somar", '{"a": 1}'), *dialect.end(Finish.LENGTH))
            self.assertEqual([type(one) for one in cut], [Ended])

    async def test_how_it_ended_is_never_guessed(self):
        for dialect in self.each():
            for finish in (Finish.LENGTH, Finish.REFUSED):
                *_, ended = await self.run_on(dialect, *dialect.end(finish))
                self.assertEqual(ended.finish, finish)
                self.assertNotIn(PRIVATE, str(ended))
            tail = [{"type": "message_stop"}] if dialect.odd.get("type") == "message_delta" else []
            self.assertEqual((await self.fails(dialect, dialect.odd, *tail)).fault, Fault.FORMAT)

    async def test_a_cut_stream_is_a_failure_that_may_have_cost(self):
        for dialect in self.each():
            for then, fault in (
                (None, Fault.UNREACHABLE),
                (httpx2.ReadError("rede"), Fault.UNREACHABLE),
                (httpx2.ReadTimeout("lento"), Fault.TIMEOUT),
            ):
                failed = await self.fails(dialect, dialect.text("Pela me"), then=then)
                self.assertEqual((failed.fault, failed.charged), (fault, None))
            failed = await self.fails(dialect, dialect.failure())
            self.assertEqual((failed.fault, failed.charged), (Fault.LIMITED, None))

    async def test_a_refusal_before_generating_costs_nothing(self):
        for dialect in self.each():
            for status, fault, charged in (
                (400, Fault.REJECTED, False),
                (401, Fault.CREDENTIALS, False),
                (402, Fault.LIMITED, False),
                (403, Fault.CREDENTIALS, False),
                (404, Fault.MODEL, False),
                (413, Fault.REJECTED, False),
                (429, Fault.LIMITED, False),
                (500, Fault.UNREACHABLE, None),
                (504, Fault.TIMEOUT, None),
                (529, Fault.OVERLOADED, False),
            ):
                failed = await self.fails(dialect, status=status)
                self.assertEqual((status, failed.fault, failed.charged), (status, fault, charged))
            for error, fault, charged in (
                (httpx2.ConnectError("x"), Fault.UNREACHABLE, False),
                (httpx2.ConnectTimeout("x"), Fault.UNREACHABLE, False),
                (httpx2.ReadTimeout("x"), Fault.TIMEOUT, None),
                (httpx2.ReadError("x"), Fault.UNREACHABLE, None),
            ):
                failed = await self.fails(dialect, answer=error)
                self.assertEqual((failed.fault, failed.charged), (fault, charged))

    async def test_the_deadline_is_of_the_whole_call_and_leaving_closes_it(self):
        for dialect in self.each():
            failed = await self.fails(dialect, dialect.text("Um"), then="silêncio", seconds=0.3)
            self.assertEqual((failed.fault, self.body.closed), (Fault.TIMEOUT, True))
            start = [dialect.start()] if hasattr(dialect, "start") else []
            body = Pieces(sse(*start, dialect.text("Um")), then="silêncio")
            transport = httpx2.MockTransport(
                lambda _, body=body: httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=body)
            )
            events = dialect.provider(SecretStr(KEY), transport).stream("m", PROMPT, seconds=5)
            self.assertEqual(await anext(events), TextDelta("Um"))
            await events.aclose()
            self.assertTrue(body.closed)

    async def test_what_is_sent(self):
        image = Prompt("Regras", (Message(Speaker.PERSON, "Veja", (Image("image/png", b"\x89PNG"),)),), (), 100)
        self.assertEqual(image.needs, {Capability.IMAGES})
        self.assertEqual(PROMPT.needs, {Capability.TOOLS})
        for dialect in self.each():
            if isinstance(dialect, GeminiDialect):
                continue  # o próprio teste, abaixo
            await self.run_on(dialect, *dialect.end(Finish.COMPLETE))
            (request,) = self.requests
            sent = json.loads(request.content)
            name, value = dialect.header
            self.assertEqual(request.headers[name], value)
            self.assertNotIn(KEY, str(sent))
            self.assertEqual((sent["model"], sent["stream"]), ("modelo", True))
            self.assertIn(321, (sent.get("max_output_tokens"), sent.get("max_tokens")))
            turns = sent.get("input") or sent["messages"]
            self.assertEqual([one["role"] for one in turns], ["user", "assistant", "user"])
            (tool,) = sent["tools"]
            self.assertTrue(tool["strict"])
            self.assertEqual(tool.get("parameters") or tool["input_schema"], TOOL.parameters)
            await self.run_on(dialect, *dialect.end(Finish.COMPLETE), prompt=image)
            sent = json.loads(self.requests[0].content)
            picture, text = (sent.get("input") or sent["messages"])[0]["content"]
            self.assertIn("iVBORw==", str(picture))
            self.assertEqual(text["text"], "Veja")
            self.assertNotIn("tool_choice", sent)

    async def test_openai_does_not_keep_the_conversation(self):
        await self.run_on(dialect := OpenAIDialect(), *dialect.end(Finish.COMPLETE))
        self.assertIs(json.loads(self.requests[0].content)["store"], False)

    async def test_a_known_event_in_another_shape_is_a_failure(self):
        for event in ({"type": "content_block_delta"}, {"type": "message_delta", "delta": None}):
            self.assertEqual((await self.fails(AnthropicDialect(), event)).fault, Fault.FORMAT)

    async def test_what_is_sent_to_gemini(self):
        dialect = GeminiDialect()
        await self.run_on(dialect, *dialect.end(Finish.COMPLETE))
        (request,) = self.requests
        sent = json.loads(request.content)
        self.assertEqual(request.url.path, "/v1beta/models/modelo:streamGenerateContent")
        self.assertEqual((dict(request.url.params), request.headers["x-goog-api-key"]), ({"alt": "sse"}, KEY))
        self.assertNotIn(KEY, str(sent) + str(request.url))
        self.assertIs(sent["store"], False)
        self.assertEqual(sent["generationConfig"]["maxOutputTokens"], 321)
        self.assertEqual([one["role"] for one in sent["contents"]], ["user", "model", "user"])
        self.assertEqual(sent["systemInstruction"], {"parts": [{"text": "Regras"}]})
        (tool,) = sent["tools"][0]["functionDeclarations"]
        self.assertEqual(tool["parameters"], {"type": "OBJECT", "properties": {}, "required": []})
        image = Prompt("Regras", (Message(Speaker.PERSON, "Veja", (Image("image/png", b"\x89PNG"),)),), (), 100)
        await self.run_on(dialect, *dialect.end(Finish.COMPLETE), prompt=image)
        sent = json.loads(self.requests[0].content)
        picture, text = sent["contents"][0]["parts"]
        self.assertEqual((picture["inlineData"]["mimeType"], text), ("image/png", {"text": "Veja"}))
        self.assertFalse({"tools", "toolConfig"} & set(sent))

    def test_every_lookup_has_a_translation_and_what_is_unknown_is_an_error(self):
        for tool in REGISTRY.values():
            made = str(schema_of(tool.spec.parameters))
            for gone in ("additionalProperties", "null'", "None"):
                self.assertNotIn(gone, made)
        self.assertEqual(
            schema_of({"type": ["string", "null"], "enum": ["a", None]}),
            {"type": "STRING", "nullable": True, "enum": ["a"]},
        )
        for odd in ({"type": ["string", "integer"]}, {"oneOf": []}, {"type": ["null"]}):
            with self.assertRaises(ValueError):
                schema_of(odd)

    async def test_gemini_ends_only_with_a_known_reason(self):
        dialect = GeminiDialect()
        blocked = {"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}, "usageMetadata": dialect.counted}
        (ended,) = await self.run_on(dialect, blocked)
        self.assertEqual((ended.finish, ended.usage), (Finish.REFUSED, Usage(50, 9, 20)))
        for reason in ("RECITATION", "SPII", "BLOCKLIST"):
            (ended,) = await self.run_on(dialect, dialect._chunk(finishReason=reason))
            self.assertEqual(ended.finish, Finish.REFUSED)
        for reason in ("OTHER", "UNEXPECTED_TOOL_CALL", "CONTINUATION", "ALGO_NOVO"):
            failed = await self.fails(dialect, dialect._chunk({"text": "Um"}, finishReason=reason))
            self.assertEqual((failed.fault, failed.charged), (Fault.FORMAT, None))
        for odd in ({"candidates": 1}, {"candidates": [{"content": {"parts": [{"functionCall": {"args": {}}}]}}]},
                    {"candidates": [{"content": {"parts": [{"text": 1}]}}]}):  # fmt: skip
            self.assertEqual((await self.fails(dialect, odd)).fault, Fault.FORMAT)

    async def test_gemini_usage_is_unknown_and_never_zero(self):
        dialect = GeminiDialect()
        for counted, usage in (
            ({}, Usage()),
            ({"promptTokenCount": 50}, Usage()),
            ({"promptTokenCount": 50, "totalTokenCount": 40}, Usage()),
            ({"promptTokenCount": 50, "totalTokenCount": 59}, Usage(50, 9, 0)),  # o raciocínio não veio separado
            ({"promptTokenCount": 50, "totalTokenCount": 55, "candidatesTokenCount": 9}, Usage(50, 9, 0)),
        ):
            (ended,) = await self.run_on(dialect, dialect._chunk(finishReason="STOP") | {"usageMetadata": counted})
            self.assertEqual(ended.usage, usage)

    async def test_two_proposals_reach_the_application_which_refuses_them(self):
        dialect = GeminiDialect()
        events = await self.run_on(dialect, *dialect.tool("somar", "{}"), *dialect.tool("somar", "{}"),
                                   *dialect.end(Finish.COMPLETE))  # fmt: skip
        self.assertEqual([type(one) for one in events], [ToolProposed, ToolProposed, Ended])

    def test_the_key_is_not_shown(self):
        for dialect in self.each():
            self.assertNotIn(KEY, str(vars(dialect.provider(SecretStr(KEY)))))


if __name__ == "__main__":
    unittest.main()
