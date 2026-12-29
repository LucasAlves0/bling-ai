"""O contrato do aviso de venda e a porta por onde ele entra, sem banco."""

import json
import unittest
from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from app_support import BASE, BLING, SETTINGS
from pos_support import ACCOUNT, SECRET, message, signed

from app.application import create_app
from app.config import BlingSettings, PosConfigurationError, PosSettings, load_pos_settings
from app.database.errors import DatabaseUnavailable
from app.integrations.codes import SecretsUnavailable
from app.learning.history import Coverage
from app.learning.simulated import SimulatedHistory
from app.pos.events import (
    SIGNATURE_HEADER,
    EventKind,
    InvalidEvent,
    IrrelevantEvent,
    read_event,
    sign,
    signature_is_valid,
    well_signed,
)
from app.pos.intake import NotAccepted, NotFromBling, Received


def body(**changes) -> bytes:
    return json.dumps(message() | changes).encode()


class ContractTests(unittest.TestCase):
    def test_reads_only_what_is_needed(self):
        found = read_event(json.dumps(message(501, "ev-9", contato={"nome": "Pessoa Fictícia"})).encode())
        self.assertEqual(
            (found.event_id, found.kind, found.account, found.order, found.store, found.seller, found.status),
            ("ev-9", EventKind.UPDATED, ACCOUNT, "501", "101", "7", "6"),
        )
        self.assertEqual(found.total, Decimal("150.5"))
        self.assertNotIn("Fictícia", repr(found))

    def test_nobody_is_not_the_same_as_not_informed(self):
        for sent, expected in (({"id": 0}, "0"), (None, None), ({"id": "7"}, None), ({"id": True}, None), (7, None)):
            with self.subTest(sent=sent):
                self.assertEqual(read_event(json.dumps(message(vendedor=sent)).encode()).seller, expected)

    def test_refuses_what_does_not_follow_the_contract(self):
        order = message()["data"]
        for content in (
            b"",
            b"[]",
            b"{",
            b"\xff\xfe",
            b"[" * 5000,
            body(version="v2"),
            body(eventId=""),
            body(eventId="x" * 101),
            body(eventId="com espaço"),
            body(companyId=7),
            body(date="ontem"),
            body(date=None),
            body(date="2026-12-24T10:00:00"),  # sem fuso, não se sabe quando foi
            body(data=[]),
            body(data=order | {"id": 0}),
            body(data=order | {"id": "501"}),
        ):
            with self.subTest(content=content[:60]), self.assertRaises(InvalidEvent):
                read_event(content)
        for name in ("product.updated", "order", "order.paid"):
            with self.subTest(name=name), self.assertRaises(IrrelevantEvent):
                read_event(body(event=name))

    def test_a_strange_total_is_not_a_total(self):
        for value in (float("nan"), float("inf"), 1e30, "150", True, None):
            with self.subTest(value=value):
                sent = message()
                sent["data"]["total"] = value
                self.assertIsNone(read_event(json.dumps(sent).encode()).total)

    def test_the_signature_is_of_the_bytes_received(self):
        content = body()
        header = sign(content, SECRET)
        self.assertTrue(signature_is_valid(content, header, SECRET))
        self.assertTrue(signature_is_valid(content, "sha256=" + header[7:].upper(), SECRET))
        same_meaning = json.dumps(json.loads(content), indent=1).encode()
        for changed, sent, secret in (
            (same_meaning, header, SECRET),
            (content, header, "outro"),
            (content, header, ""),
        ):
            self.assertFalse(signature_is_valid(changed, sent, secret))
        for sent in (None, "", header[7:], "sha1=" + header[7:], header[:-1], header + "0"):
            self.assertFalse(well_signed(sent))


class RouteTests(unittest.IsolatedAsyncioTestCase):
    """O que cada desfecho responde. O caminho com banco está em tests/integration/test_pos_intake.py."""

    def setUp(self) -> None:
        self.app = create_app(SETTINGS, BLING, pos=PosSettings(_env_file=None, events=True))
        self.app.state.database = object()
        self.path = f"/eventos/bling/{uuid4()}"

    async def send(self, *, app=None, path=None, **request) -> int:
        transport = httpx.ASGITransport(app=app or self.app)
        async with httpx.AsyncClient(transport=transport, base_url=BASE) as http:
            answer = await http.post(path or self.path, **(request or signed(message())))
        said = answer.json() if answer.content else {}
        said.pop("ocorrencia", None)  # um código aleatório, que às vezes contém o mesmo número
        self.assertNotIn("501", str(said))
        return answer.status_code

    async def test_an_occurrence_that_looks_like_the_sale_is_not_the_sale(self):
        with patch("app.database.errors.secrets.token_hex", return_value="50134afc0877"):
            down = DatabaseUnavailable()
        with patch("app.routers.events.receive", AsyncMock(side_effect=down)):
            self.assertEqual(await self.send(), 503)

    async def test_starts_turned_off(self):
        with patch("app.routers.events.receive", AsyncMock(side_effect=AssertionError("desligada"))):
            self.assertEqual(await self.send(app=create_app(SETTINGS, BLING)), 404)
        self.assertFalse(load_pos_settings(None).events)

    async def test_production_does_not_start_with_the_events_on(self):
        settings = SETTINGS.model_copy(update={"environment": "production", "public_url": "https://loja.example"})
        bling = BlingSettings(_env_file=None, callback_url="https://loja.example/auth/bling/callback")
        with self.assertRaisesRegex(PosConfigurationError, "PDV_EVENTS"):
            create_app(settings, bling, pos=PosSettings(_env_file=None, events=True))
        with self.assertRaisesRegex(PosConfigurationError, "PDV_OFFERS"):
            create_app(settings, bling, pos=PosSettings(_env_file=None, offers=True))
        with self.assertRaisesRegex(PosConfigurationError, "PDV_LEARNED"):
            create_app(settings, bling, pos=PosSettings(_env_file=None, learned=True))
        self.assertFalse(load_pos_settings(None).learned)
        invented = SimulatedHistory((), Coverage(date(2026, 1, 1), date(2026, 1, 2), True))
        with self.assertRaisesRegex(RuntimeError, "inventadas"):
            create_app(settings, bling, history_source=invented)
        with patch.dict("os.environ", {"PDV_EVENTS": "talvez"}), self.assertRaisesRegex(PosConfigurationError, "PDV_"):
            load_pos_settings(None)

    async def test_each_outcome_has_its_answer(self):
        for outcome, expected in (
            (Received.NEW, 204),
            (Received.REPEATED, 204),
            (NotFromBling(), 401),
            (InvalidEvent(), 400),
            (IrrelevantEvent(), 422),
            (DatabaseUnavailable(), 503),  # nunca uma confirmação do que não foi gravado
            (SecretsUnavailable(), 503),
        ):
            with self.subTest(outcome=outcome), patch("app.routers.events.receive", AsyncMock(side_effect=[outcome])):
                self.assertEqual(await self.send(), expected)
        refused = patch("app.routers.events.receive", AsyncMock(side_effect=NotAccepted("too_old")))
        with refused, self.assertLogs("uvicorn.error", "WARNING") as logs:
            self.assertEqual(await self.send(), 409)
        self.assertEqual(logs.output, ["WARNING:uvicorn.error:Aviso do Bling recusado: too_old"])

    async def test_what_is_refused_before_looking_for_the_secret(self):
        """O banco daqui não responde a nada: chegar até ele seria um erro."""
        sent = signed(message())
        plain = {**sent["headers"], "content-type": "text/plain"}
        self.assertEqual(await self.send(content=sent["content"], headers=plain), 415)
        self.assertEqual(await self.send(content=b"x" * 20_000, headers=sent["headers"]), 413)
        for signature in (None, "sha256=curta"):
            headers = {"content-type": "application/json", **({SIGNATURE_HEADER: signature} if signature else {})}
            self.assertEqual(await self.send(content=sent["content"], headers=headers), 401)
        self.assertEqual(await self.send(path="/eventos/bling/501"), 422)

    async def test_a_browser_on_another_site_does_not_send_events(self):
        sent = signed(message())
        headers = {**sent["headers"], "origin": "https://externo.example"}
        self.assertEqual(await self.send(content=sent["content"], headers=headers), 403)


if __name__ == "__main__":
    unittest.main()
