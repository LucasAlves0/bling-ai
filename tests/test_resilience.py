"""Repetições, pausas e contrato do Bling, com relógio e transporte simulados."""

import asyncio
import json
import unittest
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from unittest.mock import patch

import httpx2
from app_support import OWNER
from bling_support import DETAIL_PATH, PERIOD, STATUSES_PATH, SalesOrdersTestCase, order, sales_tools, text_result
from mcp_types import Tool

from app.bling_mcp import QUERY_TIMEOUT_SECONDS, READ_TOOLS, BlingReader
from app.database.errors import DatabaseUnavailable
from app.integrations.catalog import CAPABILITIES, USES, read_catalog
from app.integrations.codes import FailureCode
from app.integrations.resilience import PER_SECOND, BlingLimited, Lane, Refused, Turn, interval
from app.sales_orders import ORDER_FIELDS, list_sales_statuses

CALL = b'"tools/call"'
SECRET = "detalhe-do-provedor"


class ResilienceTestCase(SalesOrdersTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.fake.result = text_result({"data": [order(1)]})
        await self.connect()
        self.waits.clear()
        self.company.calls.clear()
        self.sent = 0

    @property
    def company(self):
        return self.store.companies[OWNER.company_id]

    def answers(self, *answers: object, content: bytes = CALL):
        """As respostas às consultas, na ordem. Depois da última, o Bling volta ao normal."""
        healthy, waiting = type(self.fake).mcp, list(answers)

        def mcp(request: httpx2.Request) -> httpx2.Response:
            if request.method != "POST" or content not in request.content:
                return healthy(self.fake, request)
            self.sent += 1
            answer = waiting.pop(0) if waiting else None
            if answer is None:
                return healthy(self.fake, request)
            if isinstance(answer, Exception):
                raise answer
            status, headers = answer if isinstance(answer, tuple) else (answer, {})
            return httpx2.Response(status, text=SECRET, headers=headers)

        return patch.object(self.fake, "mcp", mcp)


class RetryTests(ResilienceTestCase):
    async def test_a_passing_failure_is_repeated_and_the_person_gets_the_answer(self):
        for failure in (429, 500, 502, 503, 504, httpx2.ConnectError(SECRET), httpx2.ReadError(SECRET)):
            with self.subTest(failure=repr(failure)), self.answers(failure):
                self.sent = 0
                self.assertEqual((await self.query()).status_code, 200)
                self.assertEqual(self.sent, 2)
        last = self.company.calls[-1]
        self.assertEqual((last.failure, last.attempts), (None, 2))

    async def test_it_gives_up_after_three_and_waits_longer_each_time(self):
        with self.answers(*[503] * 9), self.assertLogs("uvicorn.error", "ERROR") as log:
            answer = await self.query()
        self.assertEqual((answer.status_code, self.sent), (502, 3))
        self.assertEqual(self.waits, [0.5, 1.0])
        self.assertEqual([(c.failure, c.attempts) for c in self.company.calls], [(FailureCode.UNAVAILABLE, 3)])
        self.assertNotIn(SECRET, answer.text + "".join(log.output) + self.sdk_log.getvalue())

    async def test_what_would_fail_again_is_not_repeated(self):
        for failure, code in ((403, FailureCode.FORBIDDEN), (400, FailureCode.MCP_SESSION)):
            with self.subTest(failure=failure), self.answers(*[failure] * 5), self.assertLogs("uvicorn.error", "ERROR"):
                self.sent = 0
                self.assertEqual((await self.query()).status_code, 502)
                self.assertEqual((self.sent, self.waits), (1, []))
                self.assertEqual(self.company.calls[-1].failure, code)
        self.fake.result = text_result({"error": SECRET}, isError=True)
        with self.assertLogs("uvicorn.error", "ERROR"):
            self.assertEqual((await self.query()).status_code, 502)
        self.assertEqual(self.company.calls[-1].failure, FailureCode.TOOL)
        self.fake.result = text_result({"code": "RESOURCE_NOT_FOUND"}, isError=True)
        self.assertEqual((await self.http.get(DETAIL_PATH)).status_code, 404)
        self.assertIsNone(self.company.calls[-1].failure)  # o Bling respondeu: o pedido é que não existe

    async def test_the_pause_the_bling_asks_for_is_respected_and_shared(self):
        with self.answers((429, {"retry-after": "4"})):
            self.assertEqual((await self.query()).status_code, 200)
        self.assertEqual((self.waits, self.company.held), ([4.0], [4.0]))
        self.assertTrue(self.company.calls[-1].limited)

    async def test_a_long_pause_is_told_instead_of_waited(self):
        with self.answers((429, {"retry-after": "30"})), self.assertLogs("uvicorn.error", "ERROR"):
            answer = await self.query()
        self.assertEqual((answer.status_code, answer.headers["retry-after"]), (503, "30"))
        self.assertIn("em 30 segundos", answer.json()["detail"])
        self.assertEqual((self.sent, self.waits, self.company.held), (1, [], [30.0]))

    async def test_a_full_queue_refuses_without_calling(self):
        self.store.next_turn = Turn(False, 11.2)
        with self.assertLogs("uvicorn.error", "ERROR"):
            answer = await self.query()
        self.assertEqual((answer.status_code, answer.headers["retry-after"]), (503, "12"))
        self.assertEqual((self.fake.calls, self.company.held), ([], []))
        self.store.next_turn = Turn(True, 0.6)
        self.assertEqual((await self.query()).status_code, 200)
        self.assertEqual(self.waits, [0.6])

    async def test_a_queue_that_fills_between_two_tries_is_not_a_pause_of_the_bling(self):
        """A fila daqui não pode parar a empresa toda, nem aparecer como um pedido do Bling (#191)."""
        original = type(self.store).turn

        async def turn(store, who, lane):
            await original(store, who, lane)
            return Turn(self.sent == 0, 0 if self.sent == 0 else 40.0)

        with (
            self.answers(503),
            patch.object(type(self.store), "turn", turn),
            self.assertLogs("uvicorn.error", "ERROR"),
        ):
            answer = await self.query()
        self.assertEqual((answer.status_code, answer.headers["retry-after"], self.sent), (503, "40", 1))
        self.assertEqual((self.company.held, self.company.calls[-1].limited), ([], False))

    async def test_every_try_takes_a_turn(self):
        before = self.store.turns
        with self.answers(503, 503):
            await self.query()
        self.assertEqual(self.store.turns - before, 3)

    async def test_the_whole_query_fits_in_one_deadline(self):
        """Uma resposta que demorou o prazo todo não ganha outra chance: a espera só dobraria."""
        self.waits.append(0)

        def slow(request: httpx2.Request) -> httpx2.Response:
            if CALL in request.content:
                self.waits.append(QUERY_TIMEOUT_SECONDS)
                self.sent += 1
                return httpx2.Response(503)
            return type(self.fake).mcp(self.fake, request)

        with patch.object(self.fake, "mcp", slow), self.assertLogs("uvicorn.error", "ERROR"):
            self.assertEqual((await self.query()).status_code, 502)
        self.assertEqual(self.sent, 1)

    async def test_a_long_operation_does_not_insist_on_every_page(self):
        reading = self.connection.reading()
        with self.answers(*[503] * 50):
            for _ in range(5):
                with self.assertRaises(Exception):  # noqa: B017 (o tipo é testado nos outros casos)
                    await reading.call_read_tool("listStatusModules", {})
        self.assertEqual(self.sent, 5 + 6)

    async def test_cancelling_during_the_wait_stops_everything(self):
        waiting = asyncio.Event()

        async def forever(_: float) -> None:
            waiting.set()
            await asyncio.Event().wait()

        self.connections.pace.sleep = forever
        with self.answers(*[503] * 5):
            task = asyncio.create_task(self.connection.reading().call_read_tool("listStatusModules", {}))
            await waiting.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual((self.sent, self.company.calls), (1, []))

    async def test_a_partial_total_stays_partial(self):
        self.fake.results = {
            "listStatusModules": text_result({"data": [{"id": 1, "nome": "Vendas", "descricao": ""}]}),
            "listStatusModuleTransitions": text_result(
                {"data": [{"situacaoOrigem": {"id": 9, "nome": "Atendido"}, "situacaoDestino": None}]}
            ),
        }
        self.fake.pages = [text_result({"data": [order(1)], "_meta": {"has_more": True}})]
        with self.answers(None, None, None, *[503] * 3), self.assertLogs("uvicorn.error", "WARNING"):
            body = (await self.http.get("/pedidos/vendas/total", params=PERIOD)).json()
        self.assertEqual((body["completo"], body["quantidade"], self.sent), (False, 1, 6))

    async def test_an_unwritten_note_does_not_cost_the_answer(self):
        with patch.object(self.store, "note", side_effect=DatabaseUnavailable), self.assertLogs("uvicorn.error"):
            self.assertEqual((await self.query()).status_code, 200)

    async def test_the_renewal_is_never_repeated(self):
        self.fake.accepted_token = "outro"
        refusing = patch.object(self.fake, "token", side_effect=lambda _: httpx2.Response(503))
        with refusing as token:
            answers = [await self.query() for _ in range(2)]
        self.assertEqual([answer.status_code for answer in answers], [409, 409])
        self.assertIn("conectar de novo", answers[0].json()["detail"])
        self.assertEqual((token.call_count, self.waits), (1, []))
        self.assertEqual(self.company.calls[-1].failure, FailureCode.RENEWAL_LOST)


class ContractTests(ResilienceTestCase):
    async def test_only_the_changed_query_stops_and_nothing_is_executed(self):
        self.fake.tools[0]["inputSchema"]["required"] = ["idLoja"]
        with self.assertLogs("uvicorn.error", "ERROR"):
            answer = await self.query()
        self.assertEqual(answer.status_code, 502)
        self.assertIn("mudou esta consulta", answer.json()["detail"])
        self.assertEqual((self.fake.calls, self.waits), ([], []))
        self.assertEqual(self.company.calls[-1].failure, FailureCode.CONTRACT)
        self.fake.result = text_result({"data": {"id": 1001}})
        self.assertEqual((await self.http.get(DETAIL_PATH)).status_code, 200)
        view = (await self.http.get("/integracoes")).json()["conectores"][0]
        self.assertEqual(view["contrato"]["paradas"], ["Lista de pedidos e total de vendas"])

    async def test_the_arguments_really_sent_follow_the_contract(self):
        """D6-08: o exemplo cabe no contrato novo, e a página 2 não."""
        self.fake.tools[0]["inputSchema"]["properties"]["pagina"] = {"type": "integer", "maximum": 1}
        self.assertEqual((await self.query()).status_code, 200)
        self.fake.calls.clear()
        with self.assertLogs("uvicorn.error", "ERROR"):
            answer = await self.query(pagina=2)
        self.assertEqual((answer.status_code, self.fake.calls), (502, []))
        self.assertIn("mudou esta consulta", answer.json()["detail"])
        self.assertEqual(self.company.calls[-1].failure, FailureCode.CONTRACT)
        self.fake.result = text_result({"data": {"id": 1001}})
        self.assertEqual((await self.http.get(DETAIL_PATH)).status_code, 200)  # as outras continuam

    async def test_a_total_that_the_contract_interrupts_is_partial(self):
        self.fake.tools[0]["inputSchema"]["properties"]["pagina"] = {"type": "integer", "maximum": 1}
        self.fake.results = {
            "listStatusModules": text_result({"data": [{"id": 1, "nome": "Vendas", "descricao": ""}]}),
            "listStatusModuleTransitions": text_result(
                {"data": [{"situacaoOrigem": {"id": 9, "nome": "Atendido"}, "situacaoDestino": None}]}
            ),
        }
        self.fake.pages = [text_result({"data": [order(n)], "_meta": {"has_more": n == 1}}) for n in (1, 2)]
        with self.assertLogs("uvicorn.error", "WARNING"):
            body = (await self.http.get("/pedidos/vendas/total", params=PERIOD)).json()
        self.assertEqual((body["completo"], body["quantidade"]), (False, 1))
        self.assertIn("página 2", body["motivo_incompleto"])
        listed = [call for call in self.fake.calls if call["name"] == "listSalesOrders"]
        self.assertEqual(len(listed), 1)

    async def test_an_answer_outside_the_published_contract_is_refused(self):
        self.fake.tools[0]["outputSchema"] = {"type": "object", "required": ["data"], "properties": {"data": {}}}
        with self.assertLogs("uvicorn.error", "ERROR"):
            self.assertEqual((await self.query()).status_code, 502)
        self.assertEqual(self.company.calls[-1].failure, FailureCode.CONTRACT)

    async def test_the_sample_is_what_the_queries_really_send(self):
        self.fake.results["listStatusModules"] = text_result({"data": [{"id": 1, "nome": "Vendas"}]})
        await self.query()
        await self.http.get(DETAIL_PATH)
        self.fake.result = text_result({"data": []})
        await self.http.get(STATUSES_PATH)
        sent = {call["name"]: call["arguments"] for call in self.fake.calls}
        self.assertEqual(
            {name: set(arguments) for name, arguments in sent.items()}, {k: set(v) for k, v in USES.items()}
        )
        self.assertEqual(sent["listSalesOrders"]["fields"], USES["listSalesOrders"]["fields"])
        self.assertEqual(tuple(USES["listSalesOrders"]["fields"]), ORDER_FIELDS)
        self.assertEqual(USES.keys(), READ_TOOLS)
        self.assertEqual(CAPABILITIES.keys(), READ_TOOLS)


class CatalogTests(unittest.TestCase):
    def broken(self, change) -> set[str]:
        tools = sales_tools()
        change(tools)
        return set(read_catalog(Tool.model_validate(tool) for tool in tools).broken)

    def test_what_counts_as_a_change(self):
        listing = {"listSalesOrders"}
        schema = lambda tools: tools[0]["inputSchema"]  # noqa: E731
        cases = {
            "igual": (lambda tools: None, set()),
            "outra ferramenta sumiu": (lambda tools: tools.pop(), set()),
            "parâmetro novo e opcional": (lambda tools: schema(tools)["properties"].update(novo={}), set()),
            "sumiu": (lambda tools: tools.pop(0), listing),
            "filtro sumiu": (lambda tools: schema(tools)["properties"].pop("dataFinal"), listing),
            "tipo trocado": (lambda tools: schema(tools)["properties"].update(pagina={"type": "string"}), listing),
            "obrigatório novo": (lambda tools: schema(tools).update(required=["idLoja"]), listing),
            "limite menor": (lambda tools: schema(tools)["properties"]["limite"].update(maximum=50), listing),
            "campo recusado": (
                lambda tools: schema(tools)["properties"].update(fields={"items": {"enum": ["id"]}}),
                listing,
            ),
            "virou escrita": (lambda tools: tools[0].update(annotations={"readOnlyHint": False}), listing),
            "sem parâmetros": (lambda tools: tools[0].update(inputSchema={"type": "object"}), listing),
            "esquema inválido": (lambda tools: schema(tools).update(type=5), listing),
            "referência de fora": (
                lambda tools: schema(tools)["properties"].update(pagina={"$ref": "https://externo.example/x"}),
                listing,
            ),
        }
        for name, (change, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.broken(change), expected)

    def test_the_fingerprint_follows_what_is_used(self):
        def fingerprint(change=lambda tools: None) -> bytes:
            tools = sales_tools()
            change(tools)
            return read_catalog(Tool.model_validate(tool) for tool in tools).fingerprint

        same = fingerprint()
        self.assertEqual(same, fingerprint(lambda tools: tools.reverse()))
        self.assertEqual(same, fingerprint(lambda tools: tools[0].update(description="Outra frase")))
        self.assertEqual(same, fingerprint(lambda tools: tools.pop()))
        self.assertNotEqual(same, fingerprint(lambda tools: tools[0]["inputSchema"]["properties"].pop("dataFinal")))


class PolicyTests(unittest.TestCase):
    def test_retry_after_in_seconds_or_as_a_date(self):
        soon = format_datetime(datetime.now(UTC) + timedelta(seconds=30), usegmt=True)
        for value, low, high in (("5", 5, 5), (soon, 25, 30), ("Mon, 01 Jan 2024 00:00:00 GMT", 0, 0)):
            error = Refused.read(httpx2.Response(429, headers={"retry-after": value})).error()
            self.assertIsInstance(error, BlingLimited)
            self.assertTrue(low <= error.seconds <= high, value)
        for value in ("", "-3", "logo", "1.5"):
            self.assertIsNone(Refused.read(httpx2.Response(429, headers={"retry-after": value})).retry_after)

    def test_the_lanes_together_never_pass_the_limit(self):
        for reserved in range(PER_SECOND):
            lanes = dict(interval(lane, reserved) for lane in Lane)
            self.assertLessEqual(sum(1 / seconds for seconds in lanes.values()), PER_SECOND + 1e-9)
        self.assertEqual(interval(Lane.URGENT), interval(Lane.COMMON))  # sem reserva, há uma fila só


class IntegrationsPageTests(ResilienceTestCase):
    async def view(self) -> dict:
        answer = await self.http.get("/integracoes")
        self.assertEqual((answer.status_code, answer.headers["cache-control"]), (200, "no-store"))
        for secret in (SECRET, "token-ficticio", "refresh-ficticio", "cliente-ficticio", "http", "listSalesOrders"):
            self.assertNotIn(secret, answer.text)
        first, second = answer.json()["conectores"]
        self.assertEqual((second["id"], second["disponivel"], second["acesso"]), ("bling_rest", False, None))
        return first

    async def test_reading_never_calls_and_verifying_does(self):
        self.fake.mcp_methods.clear()
        view = await self.view()
        self.assertEqual((view["acesso"], view["leitura"], view["escrita"]), ("valid", True, False))
        self.assertIsNone(view["ultima_resposta"])
        self.assertEqual(self.fake.mcp_methods, [])
        verified = await self.http.post("/integracoes/bling/verificacao")
        self.assertEqual((verified.status_code, self.fake.calls), (200, []))
        view = await self.view()
        self.assertEqual(verified.json()["conectores"][0]["contrato"]["paradas"], [])
        self.assertIsNotNone(view["ultima_resposta"])
        self.assertEqual((view["ultima_falha"], view["contrato"]["paradas"], view["tentativas"]), (None, [], 1))

    async def test_a_failed_try_is_not_a_communication(self):
        with self.answers(*[503] * 9), self.assertLogs("uvicorn.error", "ERROR"):
            await self.query()
        view = await self.view()
        self.assertIsNone(view["ultima_resposta"])
        self.assertIn("não conseguiu responder agora", view["ultima_falha"]["frase"])
        await self.query()
        view = await self.view()
        self.assertIsNone(view["ultima_falha"])  # já respondeu depois

    async def test_after_disconnecting_nothing_of_before_is_shown(self):
        await self.query()
        await self.http.post("/auth/bling/disconnect")
        view = await self.view()
        self.assertEqual((view["acesso"], view["leitura"], view["ultima_resposta"]), ("disconnected", None, None))
        self.assertEqual((await self.http.post("/integracoes/bling/verificacao")).status_code, 409)


class ReaderContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_statuses_only_need_the_reader(self):
        """Outro conector só precisa saber executar uma leitura."""

        class Reader:
            async def call_read_tool(self, name: str, arguments: dict) -> object:
                from mcp_types import CallToolResult

                data = [{"id": 1, "nome": "Vendas"}] if name == "listStatusModules" else []
                return CallToolResult.model_validate(
                    {"content": [{"type": "text", "text": json.dumps({"data": data})}]}
                )

        reader: BlingReader = Reader()
        self.assertEqual((await list_sales_statuses(reader)).statuses, [])


if __name__ == "__main__":
    unittest.main()
