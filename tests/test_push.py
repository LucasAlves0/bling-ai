"""O aviso do navegador, sem banco nem rede: para onde pode ir, o que leva e o que cada resposta significa."""

import base64
import json
import unittest
import uuid
from unittest.mock import patch

import httpx2
from app_support import SETTINGS
from cryptography.fernet import Fernet
from push_support import PUSH, FakeChrome

from app.config import PosConfigurationError, PosSettings, load_pos_settings
from app.integrations.codes import SecretsUnavailable
from app.integrations.secrets import ConnectionKeys
from app.offers.push import (
    InvalidTarget,
    Outcome,
    Target,
    WebPush,
    open_target,
    payload,
    public_key,
    push_transport,
    seal_target,
)

SETTINGS_PUSH = PosSettings(_env_file=None, **PUSH)
AVISO = uuid.uuid4()


class TargetTests(unittest.TestCase):
    def test_only_the_service_of_chrome_and_only_real_keys(self):
        good = FakeChrome().subscription
        self.assertEqual(Target.read(*good.values()), Target(*good.values()))
        for address in (
            "http://fcm.googleapis.com/fcm/send/x",
            "https://fcm.googleapis.com.exemplo.example/x",
            "https://pessoa@fcm.googleapis.com/x",
            "https://fcm.googleapis.com:8443/x",
            "https://127.0.0.1/x",
            "https://fcm.googleapis.com/x?destino=outro",
            "https://fcm.googleapis.com/x\r\nhost: outro",
            "https://fcm.googleapis.com/" + "x" * 1000,
            "",
        ):
            with self.subTest(address=address[:50]), self.assertRaises(InvalidTarget):
                Target.read(address, good["chave"], good["segredo"])
        for changes in ({"chave": "AAAA"}, {"segredo": "AAAA"}, {"chave": "não é base64"}):
            with self.subTest(changes=changes), self.assertRaises(InvalidTarget):
                Target.read(*(good | changes).values())

    def test_the_address_is_sealed_for_one_company_and_one_subscription(self):
        keys, target = ConnectionKeys({1: Fernet(Fernet.generate_key())}), FakeChrome().target
        company, subscription = uuid.uuid4(), uuid.uuid4()
        sealed = seal_target(keys, company, subscription, target)
        # O texto cifrado é aleatório, e três letras aparecem nele por acaso. O endereço inteiro, não: nem como está,
        # nem só codificado.
        self.assertNotIn(b"fcm.googleapis.com", sealed + base64.urlsafe_b64decode(sealed))
        self.assertEqual(open_target(keys, company, subscription, 1, sealed), target)
        self.assertNotIn("fcm", repr(target))
        for other in ((uuid.uuid4(), subscription), (company, uuid.uuid4())):
            with self.assertLogs("uvicorn.error", "ERROR"), self.assertRaises(SecretsUnavailable):
                open_target(keys, *other, 1, sealed)


class WebPushTests(unittest.IsolatedAsyncioTestCase):
    async def send(self, answer, chrome=None):
        self.requests = []

        def handle(request: httpx2.Request) -> httpx2.Response:
            self.requests.append(request)
            if isinstance(answer, Exception):
                raise answer
            return httpx2.Response(answer, text="detalhe do serviço", headers={"location": "https://127.0.0.1/"})

        web = WebPush(SETTINGS_PUSH, httpx2.MockTransport(handle))
        return await web.send((chrome or FakeChrome()).target, payload(AVISO), push=AVISO, seconds=90)

    async def test_only_the_browser_can_read_it_and_it_says_almost_nothing(self):
        chrome = FakeChrome()
        self.assertEqual((await self.send(201, chrome)).outcome, Outcome.ACCEPTED)
        [request] = self.requests
        self.assertEqual(str(request.url), chrome.endpoint)
        self.assertNotIn(str(AVISO).encode(), request.content)
        self.assertEqual(chrome.open(request.content), {"aviso": str(AVISO)})
        with self.assertRaises(Exception):  # noqa: B017 (a biblioteca não documenta qual)
            FakeChrome().open(request.content)
        self.assertEqual((request.headers["ttl"], request.headers["topic"]), ("90", AVISO.hex))
        token, key = request.headers["authorization"].removeprefix("vapid ").split(",")
        self.assertEqual(key, f"k={public_key(SETTINGS_PUSH)}")
        self.assertNotIn(PUSH["push_key"], str(request.headers))
        self.assertEqual(token.count("."), 2)

    async def test_each_answer_has_one_meaning_and_no_text_of_the_service(self):
        for answer, outcome in (
            (200, Outcome.ACCEPTED),
            (302, Outcome.REFUSED),  # um desvio não é seguido
            (400, Outcome.REFUSED),
            (403, Outcome.REFUSED),
            (404, Outcome.GONE),
            (410, Outcome.GONE),
            (429, Outcome.RETRY),
            (503, Outcome.RETRY),
            (httpx2.ConnectError("detalhe da rede"), Outcome.RETRY),
        ):
            with self.subTest(answer=str(answer)):
                found = await self.send(answer)
                self.assertEqual(found.outcome, outcome)
                self.assertNotIn("detalhe", str(found))
                self.assertEqual(len(self.requests), 1)

    async def test_an_address_outside_the_list_is_never_reached(self):
        chrome = FakeChrome()
        chrome.endpoint = "https://127.0.0.1/x"
        self.assertEqual((await self.send(201, chrome)).outcome, Outcome.GONE)
        self.assertEqual(self.requests, [])


class SettingsTests(unittest.TestCase):
    def test_off_until_everything_is_chosen(self):
        off = load_pos_settings(None)
        self.assertEqual((off.push, public_key(off), push_transport(off)), (False, None, None))
        SETTINGS_PUSH.check(SETTINGS)
        self.assertIsInstance(push_transport(SETTINGS_PUSH), WebPush)
        for changes in ({"offers": False}, {"push_key": ""}, {"push_contact": ""}):
            with self.subTest(changes=changes), self.assertRaisesRegex(PosConfigurationError, "PDV_PUSH"):
                PosSettings(_env_file=None, **(PUSH | changes)).check(SETTINGS)
        production = SETTINGS.model_copy(update={"environment": "production"})
        with self.assertRaises(PosConfigurationError):
            SETTINGS_PUSH.check(production)

    def test_a_wrong_key_is_never_shown(self):
        with (
            patch.dict("os.environ", {"PDV_PUSH_KEY": "chave-errada", "PDV_PUSH_CONTACT": "alguem"}),
            self.assertRaises(PosConfigurationError) as refused,
        ):
            load_pos_settings(None)
        self.assertIn("PDV_PUSH_CONTACT, PDV_PUSH_KEY", str(refused.exception))
        self.assertNotIn("chave-errada", str(refused.exception))
        self.assertNotIn(PUSH["push_key"], repr(SETTINGS_PUSH) + json.dumps(str(SETTINGS_PUSH)))


if __name__ == "__main__":
    unittest.main()
