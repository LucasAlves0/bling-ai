"""Pareamento, entrega por dispositivo e as páginas locais."""

import re
import unittest
from unittest.mock import patch

from experiments.pos_monitoring import devices
from experiments.pos_monitoring.apps import COOKIE, create_panel
from experiments.pos_monitoring.devices import PairingRefused
from experiments.pos_monitoring.simulator import PERSONAL_DATA
from experiments.pos_monitoring.tests.support import SECRET, STORE_A, A, B, PosTestCase, X, Y


class RegistryTests(PosTestCase):
    async def test_code_works_once(self):
        registry = self.runtime.devices
        code = registry.create_code(A, None, "Caixa")
        self.assertRegex(code, r"^[A-HJKMNP-Z2-9]{8}$")
        self.assertNotIn(code, repr(vars(registry)))
        device, token = registry.redeem(f" {code.lower()} ")
        self.assertIs(registry.authenticate(token), device)
        self.assertNotIn(token, repr(device))
        with self.assertRaises(PairingRefused):
            registry.redeem(code)

    async def test_code_expires_and_a_new_one_replaces_it(self):
        registry = self.runtime.devices
        old, new = registry.create_code(A, None, "x"), registry.create_code(A, None, "x")
        with self.assertRaises(PairingRefused):
            registry.redeem(old)
        self.clock.extra = devices.CODE_TTL_SECONDS + 1
        with self.assertRaises(PairingRefused):
            registry.redeem(new)

    async def test_guessing_is_limited(self):
        registry = self.runtime.devices
        code = registry.create_code(A, None, "x")
        for _ in range(devices.MAX_FAILURES):
            with self.assertRaises(PairingRefused):
                registry.redeem("AAAAAAAA")
        with self.assertRaises(PairingRefused):  # nem o código certo passa durante o bloqueio
            registry.redeem(code)
        self.clock.extra = devices.FAILURE_WINDOW_SECONDS + 1
        self.assertIsNotNone(registry.redeem(registry.create_code(A, None, "x")))

    async def test_a_seller_has_a_single_destination(self):
        first, second = self.pair(), self.pair()
        self.assertEqual((first.ended, self.runtime.devices.for_seller(A)), ("substituido", second))

    async def test_pairing_never_outlives_the_experiment(self):
        self.clock.extra = 7.5 * 3600
        device = self.pair()
        self.clock.extra = 8 * 3600 + 1
        self.assertIsNone(self.runtime.devices.for_seller(A))
        self.assertEqual(device.ended, "expirado")

    async def test_unknown_tokens(self):
        self.pair()
        for token in (None, "", "x" * 43):
            self.assertIsNone(self.runtime.devices.authenticate(token))


class StreamTests(PosTestCase):
    async def test_unconfirmed_notice_is_sent_again_after_a_reconnection(self):
        device = self.pair()
        await self.sim.sale().set(X, 1)
        await self.monitor.idle()
        first, second = await self.delivered(device), await self.delivered(device)
        self.assertEqual((len(first), first), (1, second))
        self.assertEqual(self.metrics.counters["avisos_enviados"], 1)
        self.assertEqual(self.metrics.counters["avisos_reenviados"], 1)
        self.monitor.receipt(first[0], "exibido", self.clock.now(), 1)
        self.assertEqual(await self.delivered(device), [])

    async def test_new_tab_replaces_the_previous_one(self):
        device = self.pair()
        first, second = self.runtime.devices.stream(device), self.runtime.devices.stream(device)
        self.assertEqual((await anext(first))[0], "conectado")
        self.assertEqual((await anext(second))[0], "conectado")
        self.assertEqual([kind async for kind, _ in first], ["substituida"])
        self.assertTrue(device.connected)
        await second.aclose()
        self.assertFalse(device.connected)

    async def test_revocation_and_expiration_close_the_channel(self):
        for reason in ("revogado", "expirado"):
            with self.subTest(reason):
                device = self.pair()
                stream = self.runtime.devices.stream(device)
                await anext(stream)
                if reason == "revogado":
                    self.runtime.devices.revoke(device.id)
                else:
                    self.clock.extra = 9 * 3600
                self.assertEqual(await anext(stream), ("encerrada", reason))

    async def test_heartbeat(self):
        with patch.object(devices, "HEARTBEAT_SECONDS", 0.01):
            stream = self.runtime.devices.stream(self.pair())
            self.assertEqual([(await anext(stream))[0] for _ in range(3)], ["conectado", "pulso", "pulso"])
            await stream.aclose()


class DevicePageTests(PosTestCase):
    async def paired(self, seller: int = A):
        client = self.client(self.device_app)
        response = await client.post(
            "/api/pareamento", json={"codigo": self.runtime.devices.create_code(seller, None, "Caixa")}
        )
        self.assertEqual(response.status_code, 200)
        return client, response, self.runtime.devices.for_seller(seller)

    async def notice(self, client, device, seller: int = A):
        await self.sim.sale(seller).set(X, 1)
        await self.monitor.idle()
        return (await self.delivered(device))[-1]

    async def test_cookie_is_out_of_reach_of_scripts_and_other_sites(self):
        _, response, _ = await self.paired()
        cookie = response.headers["set-cookie"].lower()
        for attribute in ("httponly", "samesite=strict", "path=/api"):
            self.assertIn(attribute, cookie)
        self.assertNotIn(response.cookies[COOKIE], response.text)

    async def test_everything_but_pairing_requires_the_cookie(self):
        client = self.client(self.device_app)
        calls = [("GET", "/api/sessao"), ("DELETE", "/api/sessao"), ("GET", "/api/avisos"), ("GET", "/api/relogio")]
        calls += [("PATCH", "/api/sessao"), ("POST", "/api/recibos"), ("POST", "/api/avaliacoes")]
        body = {"id": "x", "resultado": "exibido", "recebido_em_ms": 1.8e12, "diferenca_ms": 0, "correto": True}
        for method, path in calls:
            with self.subTest(path=path, method=method):
                response = await client.request(method, path, json=None if method in ("GET", "DELETE") else body)
                self.assertEqual(response.status_code, 401)
        self.assertEqual((await client.post("/api/pareamento", json={"codigo": "ERRADO"})).status_code, 403)

    async def test_session_controls(self):
        client, _, device = await self.paired()
        view = (await client.patch("/api/sessao", json={"pausado": True, "permissao": "granted"})).json()
        self.assertEqual((view["pausado"], device.permission), (True, "granted"))
        self.assertGreater((await client.get("/api/relogio")).json()["agora_ms"], 1.7e12)
        self.assertEqual((await client.delete("/api/sessao")).status_code, 204)
        self.assertEqual((await client.get("/api/sessao")).status_code, 401)

    async def test_a_shared_browser_belongs_to_the_last_seller_paired(self):
        client, _, device_a = await self.paired(A)
        code = self.runtime.devices.create_code(B, None, "Caixa")
        self.assertEqual((await client.post("/api/pareamento", json={"codigo": "ERRADO"})).status_code, 403)
        self.assertIsNone(device_a.ended)  # um código errado não desfaz o pareamento atual
        await client.post("/api/pareamento", json={"codigo": code})
        self.assertEqual(device_a.ended, "encerrado")
        self.assertIsNone(self.runtime.devices.for_seller(A))
        self.assertIsNotNone(self.runtime.devices.for_seller(B))

    async def test_pausing_cancels_what_was_waiting(self):
        client, _, device = await self.paired()
        await self.sim.sale().set(X, 1)
        await self.monitor.idle()
        await client.patch("/api/sessao", json={"pausado": True})
        self.assertEqual(await self.delivered(device), [])
        self.assertEqual(self.notices(device)[0].status, "cancelado")

    async def test_a_device_cannot_act_on_the_notice_of_another(self):
        a, _, device_a = await self.paired(A)
        b, _, _ = await self.paired(B)
        notice = await self.notice(a, device_a)
        receipt = {"id": notice.id, "resultado": "exibido", "recebido_em_ms": self.clock.now().timestamp() * 1000}
        receipt |= {"diferenca_ms": 0, "exibicao_ms": 5}
        rating = {"id": notice.id, "correto": True}
        self.assertEqual((await b.post("/api/recibos", json=receipt)).status_code, 404)
        self.assertEqual((await b.post("/api/avaliacoes", json=rating)).status_code, 404)
        self.assertEqual((await a.post("/api/recibos", json=receipt)).status_code, 204)
        self.assertEqual((await a.post("/api/avaliacoes", json=rating)).status_code, 204)
        self.assertEqual(self.last().result, "aviso_exibido")

    async def test_out_of_range_receipts(self):
        client, _, device = await self.paired()
        notice = await self.notice(client, device)
        good = {"id": notice.id, "resultado": "exibido", "recebido_em_ms": 1.8e12, "diferenca_ms": 0}
        for change in ({"recebido_em_ms": 1e20}, {"diferenca_ms": -1e15}, {"exibicao_ms": -1}, {"resultado": "x"}):
            with self.subTest(change=change):
                self.assertEqual((await client.post("/api/recibos", json=good | change)).status_code, 422)

    async def test_notice_carries_nothing_about_the_order(self):
        _, _, device = await self.paired()
        notice = await self.notice(None, device)
        visible = f"{notice.id} {notice.title} {notice.message}"
        for value in (X, Y, str(A), str(self.last().event.order_id), PERSONAL_DATA):
            self.assertNotIn(value, visible)


class PageSafetyTests(PosTestCase):
    async def test_only_local_hosts_and_origins(self):
        for app in (create_panel(self.runtime), self.device_app):
            client = self.client(app)
            self.assertEqual((await client.get("/", headers={"Host": "tunel.example"})).status_code, 400)
            attack = await client.post("/api/limpeza", headers={"Origin": "https://externo.example"})
            self.assertEqual(attack.status_code, 403)
            page = await client.get("/")
            self.assertEqual(page.status_code, 200)
            self.assertIn("default-src 'none'", page.headers["content-security-policy"])
            self.assertNotIn("access-control-allow-origin", page.headers)

    async def test_scripts_have_the_right_type_on_any_windows(self):
        for client in (self.panel, self.client(self.device_app)):
            for path in ("/static/app.js", "/shared/dom.js"):
                self.assertRegex((await client.get(path)).headers["content-type"], "^text/javascript")

    async def test_device_page_has_no_diagnostics(self):
        client = self.client(self.device_app)
        for path in ("/api/estado", "/api/relatorio", "/api/pareamentos", "/webhooks/bling", "/docs"):
            self.assertEqual((await client.get(path)).status_code, 404)


class PanelTests(PosTestCase):
    async def test_pairing_revocation_and_switches(self):
        self.assertEqual((await self.panel.get("/api/estado")).json()["vendedores"], [])
        await self.sim.sale().set(X, 1)
        await self.monitor.idle()
        state = (await self.panel.get("/api/estado")).json()
        seller, store = state["vendedores"][0]["apelido"], state["lojas"][0]["apelido"]
        body = {"vendedor": seller, "loja": store, "nome": "Caixa 1"}
        code = (await self.panel.post("/api/pareamentos", json=body)).json()["codigo"]
        self.runtime.devices.redeem(code)
        paired = (await self.panel.get("/api/estado")).json()["dispositivos"][0]
        self.assertEqual((paired["nome"], paired["vendedor"], paired["loja"]), ("Caixa 1", seller, store))
        self.assertEqual((await self.panel.delete(f"/api/dispositivos/{paired['id']}")).status_code, 204)
        self.assertEqual((await self.panel.delete(f"/api/dispositivos/{paired['id']}")).status_code, 404)
        unknown = await self.panel.post("/api/pareamentos", json=body | {"vendedor": str(A)})
        self.assertEqual(unknown.status_code, 404)
        self.assertFalse((await self.panel.post("/api/avisos", json={"ligados": False})).json()["avisos_ligados"])
        self.assertEqual((await self.panel.post("/api/marcas", json={"descricao": "x"})).status_code, 201)
        self.assertEqual((await self.panel.post("/api/limpeza")).status_code, 204)
        self.assertEqual((await self.panel.get("/api/estado")).json()["eventos"], [])

    async def test_state_has_no_real_identifiers(self):
        sale = self.sim.sale()
        await sale.set(X, 1)
        await self.monitor.idle()
        text = (await self.panel.get("/api/estado")).text
        event = self.last().event
        for value in (str(sale.id), str(A), str(STORE_A), event.event_id, event.company_id, SECRET, PERSONAL_DATA):
            self.assertNotIn(value, text)

    async def test_authorization_belongs_to_the_real_mode(self):
        self.assertEqual((await self.panel.post("/api/bling/autorizacao")).status_code, 409)
        response = await self.panel.get("/oauth/callback", params={"code": "segredo-x", "state": "segredo-y"})
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("segredo", response.text)

    async def test_strange_callbacks_never_become_an_internal_error(self):
        for query in (
            "",
            "?state=",
            "?code=c",
            "?code=c&state=%ED%A0%80",
            "?code=c&state=%FF",
            "?state=a&state=b&code=c",
        ):
            with self.subTest(query=query):
                self.assertEqual((await self.panel.get(f"/oauth/callback{query}")).status_code, 400)


class RealModeTests(PosTestCase):
    changes = {"mode": "real", "bling_client_id": "cliente", "company_id": ""}

    async def asyncSetUp(self) -> None:
        from experiments.pos_monitoring.bling_api import BlingReader

        async def simulated_token(reader, form):
            return "a", "b"

        patcher = patch.object(BlingReader, "_request_token", simulated_token)
        patcher.start()
        self.addCleanup(patcher.stop)
        with patch("experiments.pos_monitoring.monitor.Monitor.prepare"):
            await super().asyncSetUp()

    async def test_authorization_discovers_the_company_and_the_statuses(self):
        self.assertEqual((await self.sim.send(await self.sim.sale().set(X, 1, notify=False))), 503)
        url = (await self.panel.post("/api/bling/autorizacao")).json()["url"]
        state = re.search(r"state=([^&]+)", url)[1]
        response = await self.panel.get("/oauth/callback", params={"code": "c", "state": state})
        self.assertEqual(response.json()["status"], "autorizado")
        ready = (await self.panel.get("/api/estado")).json()
        self.assertEqual((ready["empresa_conhecida"], ready["situacoes_lidas"], ready["regra"]), (True, 3, False))
        self.assertEqual(await self.sim.sale().set(X, 1) and self.last().result, "na_fila")
        await self.monitor.idle()
        self.assertEqual(self.last().reason, "sem_oportunidade")  # sem regra autorizada, só observa

    async def test_panel_does_not_link_notices_to_real_orders(self):
        self.assertEqual((await self.panel.get("/api/simulador/avisos")).status_code, 404)

    async def test_preparation_failure_is_reported_by_code(self):
        self.bling.failures = 9
        url = (await self.panel.post("/api/bling/autorizacao")).json()["url"]
        state = re.search(r"state=([^&]+)", url)[1]
        response = await self.panel.get("/oauth/callback", params={"code": "c", "state": state})
        self.assertEqual(response.status_code, 502)
        self.assertIn("bling_indisponivel", response.text)
        self.assertNotIn(PERSONAL_DATA, response.text)


if __name__ == "__main__":
    unittest.main()
