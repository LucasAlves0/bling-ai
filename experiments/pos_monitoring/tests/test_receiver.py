"""Webhook: autenticidade, formato, limites, duplicidade e o que a porta pública expõe."""

import asyncio
import json
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from experiments.pos_monitoring import apps, monitor
from experiments.pos_monitoring.simulator import PERSONAL_DATA
from experiments.pos_monitoring.tests.support import SECRET, PosTestCase, X, settings
from experiments.pos_monitoring.webhook import SIGNATURE_HEADER, sign, signature_is_valid

PATH = apps.WEBHOOK_PATH


class SignatureTests(unittest.TestCase):
    def test_known_vector(self):
        # Vetor público do HMAC-SHA256, calculado fora deste código.
        body = b"The quick brown fox jumps over the lazy dog"
        digest = "f7bc83f430538424b13298e6aa6fb143ef4d59a14946175997479dbc2d1a3cd8"
        self.assertTrue(signature_is_valid(body, f"sha256={digest}", "key"))
        self.assertTrue(signature_is_valid(body, f"sha256={digest.upper()}", "key"))

    def test_malformed_headers_and_empty_secret(self):
        body, digest = b"{}", sign(b"{}", SECRET).removeprefix("sha256=")
        for header in (None, "", digest, f"sha1={digest}", f"sha256={digest[:-1]}", f"sha256={digest}0", "sha256=é"):
            with self.subTest(header=header):
                self.assertFalse(signature_is_valid(body, header, SECRET))
        self.assertFalse(signature_is_valid(body, sign(body, ""), ""))


class ReceiverTests(PosTestCase):
    async def message(self, **changes: object) -> dict:
        return {**await self.sim.sale().set(X, 1, notify=False), **changes}

    async def post(self, body: bytes, signature: str | None = None):
        headers = {SIGNATURE_HEADER: signature if signature is not None else sign(body, SECRET)}
        return await self.receiver.post(PATH, content=body, headers=headers)

    async def test_valid_event_is_accepted_once(self):
        message = await self.message()
        body = json.dumps(message).encode()
        first, second = await self.post(body), await self.post(body)
        self.assertEqual([first.json(), second.json()], [{"status": "aceito"}, {"status": "duplicado"}])
        self.assertEqual((first.status_code, second.status_code, len(self.monitor.timeline)), (200, 200, 1))

    async def test_simultaneous_deliveries_have_a_single_effect(self):
        body = json.dumps(await self.message()).encode()
        answers = [r.json()["status"] for r in await asyncio.gather(*(self.post(body) for _ in range(20)))]
        self.assertEqual((answers.count("aceito"), answers.count("duplicado")), (1, 19))
        await self.monitor.idle()
        self.assertEqual(sum("/pedidos/" in call for call in self.bling.calls), 1)

    async def test_missing_wrong_or_malformed_signature(self):
        body = json.dumps(await self.message()).encode()
        self.assertEqual((await self.receiver.post(PATH, content=body)).status_code, 401)
        for signature in ("", "sha256=", "sha256=" + "0" * 64, sign(body, "outro")):
            with self.subTest(signature=signature[:12]):
                self.assertEqual((await self.post(body, signature)).status_code, 401)
        self.assertEqual((self.metrics.rejected["assinatura"], len(self.monitor.timeline)), (5, 0))

    async def test_body_changed_after_signing(self):
        # Mesmo JSON com outros bytes: a assinatura cobre os bytes, não o significado.
        message = await self.message()
        signature = sign(json.dumps(message).encode(), SECRET)
        self.assertEqual((await self.post(json.dumps(message, indent=1).encode(), signature)).status_code, 401)

    async def test_other_company_is_refused(self):
        body = json.dumps(await self.message(companyId="outra-empresa")).encode()
        self.assertEqual((await self.post(body)).status_code, 403)
        self.assertEqual(len(self.monitor.timeline), 0)

    async def test_company_still_unknown_asks_for_a_new_attempt(self):
        self.monitor.company_id = None
        body = json.dumps(await self.message()).encode()
        self.assertEqual((await self.post(body)).status_code, 503)
        self.monitor.company_id = json.loads(body)["companyId"]
        self.assertEqual((await self.post(body)).json(), {"status": "aceito"})  # a recusa não marcou o evento

    async def test_signed_but_invalid_messages(self):
        good = await self.message()
        data = good["data"]
        bad = [b"", b"{", b"[]", b"null", b"\xff\xfe", b"[" * 60_000]
        bad += [
            json.dumps({**good, **change}).encode()
            for change in (
                {"eventId": ""},
                {"eventId": 7},
                {"eventId": "x" * 101},
                {"companyId": None},
                {"date": "ontem"},
                {"date": "2026-12-22T10:00:00"},
                {"date": None},
                {"version": "v2"},
                {"event": None},
                {"data": None},
                {"data": {**data, "id": 0}},
                {"data": {**data, "id": True}},
                {"data": {**data, "id": "1"}},
            )
        ]
        for body in bad:
            with self.subTest(body=body[:60]):
                response = await self.post(body)
                self.assertEqual((response.status_code, response.json()), (400, {"detail": "Bad Request"}))
        self.assertEqual(len(self.monitor.timeline), 0)

    async def test_authentic_events_of_other_resources_are_ignored_with_success(self):
        for name in ("product.updated", "stock.created", "order.archived"):
            with self.subTest(event=name):
                response = await self.post(json.dumps(await self.message(event=name)).encode())
                self.assertEqual((response.status_code, response.json()), (200, {"status": "ignorado"}))
        self.assertEqual(len(self.monitor.timeline), 0)

    async def test_large_body_is_refused_before_the_signature(self):
        self.assertEqual((await self.post(b"x" * (apps.MAX_BODY_BYTES + 1))).status_code, 413)

        async def chunks():  # sem Content-Length, como em um envio em pedaços
            for _ in range(20):
                yield b"x" * 8192

        self.assertEqual((await self.receiver.post(PATH, content=chunks())).status_code, 413)

    async def test_slow_body_is_dropped(self):
        async def never_ends():
            yield b"{"
            await asyncio.sleep(5)

        with patch.object(apps, "BODY_TIMEOUT_SECONDS", 0.02):
            self.assertEqual((await self.receiver.post(PATH, content=never_ends())).status_code, 408)

    async def test_full_queue_asks_for_a_new_attempt(self):
        body = json.dumps(await self.message()).encode()
        with patch.object(monitor, "MAX_WAITING_EVENTS", 0):
            self.assertEqual((await self.post(body)).status_code, 503)
        self.assertEqual((await self.post(body)).json(), {"status": "aceito"})

    async def test_after_the_experiment_nothing_is_stored(self):
        self.clock.extra = 9 * 3600
        response = await self.post(json.dumps(await self.message()).encode())
        self.assertEqual((response.json(), len(self.monitor.timeline)), ({"status": "ignorado"}, 0))

    async def test_answer_does_not_wait_for_bling(self):
        self.bling.latency = 0.5
        body = json.dumps(await self.message()).encode()
        async with asyncio.timeout(0.4):
            self.assertEqual((await self.post(body)).status_code, 200)

    async def test_public_port_exposes_only_two_routes(self):
        self.assertEqual((await self.receiver.get("/health")).json(), {"status": "OK"})
        for path in ("/", "/docs", "/openapi.json", "/api/estado", "/api/sessao", "/static/app.js", "/oauth/callback"):
            with self.subTest(path=path):
                self.assertEqual((await self.receiver.get(path)).status_code, 404)
        self.assertEqual((await self.receiver.get(PATH)).status_code, 405)

    async def test_nothing_sensitive_reaches_logs_or_answers(self):
        self.pair()
        with self.assertLogs(level="DEBUG") as log:
            message = await self.message()
            answer = await self.post(json.dumps(message).encode())
            await self.post(b"{", sign(b"{", SECRET))
            self.bling.failures = 9
            await self.sim.sale().set(X, 1)
            await self.monitor.idle()
        for text in ("\n".join(log.output), answer.text):
            for value in (SECRET, PERSONAL_DATA, message["eventId"], message["companyId"], "sha256="):
                self.assertNotIn(value, text)


class SettingsTests(unittest.TestCase):
    def test_off_by_default(self):
        from experiments.pos_monitoring.config import PosSettings

        with patch.dict("os.environ", clear=True):
            self.assertEqual(PosSettings(_env_file=None).mode, "off")

    def test_invalid_combinations(self):
        for changes in (
            {"mode": "real", "bling_client_secret": ""},
            {"mode": "real", "bling_client_id": "x", "simulator_url": "http://127.0.0.1:1"},
            {"simulator_url": "https://externo.example"},
            {"trigger_code": "1"},
            {"trigger_code": "1", "suggestion_code": "1"},
            {"requests_per_second": 4},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                settings(**changes)

    def test_real_mode_has_no_default_rule(self):
        self.assertEqual(settings(mode="real", bling_client_id="x").trigger_code, "")


if __name__ == "__main__":
    unittest.main()
