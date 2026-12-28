"""Recuperar e trocar a senha pelas rotas reais: o que a resposta revela, o cookie e as recusas."""

import asyncio
import time
import unittest
from unittest.mock import patch

import test_factor_routes
from invitation_support import NEW_PASSWORD, PASSWORD, SETTINGS
from session_support import ANA, FABIO
from test_recovery import RecoveryTestCase
from test_session_routes import ORDERS, SessionRouteTestCase


class RouteRecoveryTestCase(SessionRouteTestCase, RecoveryTestCase):
    use = test_factor_routes.FactorRouteTests.use  # importar a classe repetiria os testes dela aqui
    enrolled = test_factor_routes.FactorRouteTests.enrolled

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.use(SETTINGS)


class RecoveryRouteTests(RouteRecoveryTestCase):
    async def test_answer_is_the_same_with_or_without_an_account(self):
        """Mesmo código, mesmo corpo, mesmos cabeçalhos e quase o mesmo tempo."""
        answers, times = [], []
        for address in (self.email(ANA), "ninguem@demo.example", self.email(ANA)):  # o último está no limite
            began = time.monotonic()
            answers.append(await self.tab().post("/senha/recuperacao", email=address))
            times.append(time.monotonic() - began)
        self.assertEqual({(a.status_code, a.text) for a in answers}, {(202, '{"resultado":"pedido"}')})
        self.assertEqual(len({frozenset(dict(a.headers).items()) for a in answers}), 1)
        self.assertGreaterEqual(round(min(times), 2), 0.39)  # o relógio do Windows anda de 16 em 16 ms
        self.assertEqual(self.value("SELECT count(*) FROM outgoing_emails"), 1)
        for bad in ("sem-arroba", "a" * 250 + "@demo.example"):
            self.assertEqual((await self.tab().post("/senha/recuperacao", email=bad)).status_code, 422)

    async def test_whole_way_with_the_second_factor(self):
        inside, _ = await self.enrolled()
        code = await self.link(ANA)
        tab = self.tab()
        view = await tab.post("/senha/consulta", codigo=code)
        self.assertEqual(view.json(), {"email": self.email(ANA), "segundo_fator": True})
        self.assertEqual(view.headers["cache-control"], "no-store")
        new = {"codigo": code, "nova_senha": NEW_PASSWORD}
        self.refused(await tab.post("/senha/redefinicao", **new), 403, "segundo_fator")
        self.refused(await tab.post("/senha/redefinicao", **new | {"nova_senha": "curta"}), 422, "senha_fraca")
        with self.assertLogs("app.access", "WARNING"):
            self.refused(
                await tab.post("/senha/redefinicao", **new, codigo_autenticador=self.wrong(ANA)), 403, "codigo_recusado"
            )
        done = await tab.post("/senha/redefinicao", **new, codigo_autenticador=self.code(ANA))
        self.assertEqual((done.status_code, done.json()), (200, {"resultado": "trocada"}))
        self.assertNotIn("set-cookie", done.headers)  # redefinir não entra
        self.refused(await inside.get(ORDERS), 401, "sessao_encerrada")
        self.refused(await tab.post("/senha/redefinicao", **new), 410, "link_recusado")
        self.refused(await tab.post("/senha/consulta", codigo="x" * 43), 404, "link_recusado")

    async def test_changing_from_inside(self):
        browser, _ = await self.enrolled()
        other = await self.signed_in(ANA)
        before = browser.code
        body = {"senha": PASSWORD, "nova_senha": NEW_PASSWORD}
        self.refused(await browser.post("/sessao/senha", **body), 403, "segundo_fator")
        self.refused(
            await browser.post("/sessao/senha", **body | {"senha": "não é a dela"}, codigo="123456"),
            403,
            "senha_recusada",
        )
        done = await browser.post("/sessao/senha", **body, codigo=self.code(ANA))
        self.assertEqual(done.json(), {"etapa": "pronta", "trocada": True})
        self.assertNotEqual(browser.code, before)
        self.assertEqual((await browser.get("/sessao")).json()["etapa"], "pronta")
        self.refused(await other.get("/sessao"), 401, "sessao_encerrada")

    async def test_wrong_code_does_not_change_and_the_browser_keeps_its_session(self):
        browser, _ = await self.enrolled()
        with self.assertLogs("app.access", "WARNING"):
            answer = await browser.post(
                "/sessao/senha", senha=PASSWORD, nova_senha=NEW_PASSWORD, codigo=self.wrong(ANA)
            )
        self.assertEqual(answer.json(), {"etapa": "segundo_fator", "trocada": False})
        self.assertEqual((await browser.get("/sessao")).json()["etapa"], "segundo_fator")
        self.assertEqual((await browser.post("/sessao/fator", codigo=self.code(ANA))).json(), {"etapa": "pronta"})

    async def test_lost_phone(self):
        _, enrolled = await self.enrolled()
        browser = await self.signed_in(ANA)
        answer = await browser.post("/sessao/fator", codigo=enrolled["codigos"][0], perdi_o_aparelho=True)
        self.assertEqual(answer.json(), {"etapa": "cadastro_fator"})
        self.refused(await browser.get(ORDERS), 403, "cadastrar_fator")
        await browser.post("/sessao/fator/cadastro")
        done = await browser.post("/sessao/fator/ativacao", codigo=self.code(ANA, pending=True))
        self.assertEqual(done.json()["etapa"], "pronta")

    async def test_origin_limit_in_the_routes(self):
        """Com o limite ligado, três contas recusadas do mesmo lugar seguram a quarta, inclusive em um pedido."""
        self.use(SETTINGS.model_copy(update={"origin_limit": 3}))
        with patch("app.access.origins.origin_of", return_value="203.0.113.7"), self.assertLogs("app.access"):
            for name in ("um", "dois"):
                answer = await self.tab().post("/sessao", email=f"{name}@demo.example", senha=PASSWORD)
                self.refused(answer, 401, "senha_recusada")
            await self.tab().post("/senha/recuperacao", email="tres@demo.example")
            for path, body in (("/sessao", {"senha": PASSWORD}), ("/senha/recuperacao", {})):
                answer = await self.tab().post(path, email=self.email(FABIO), **body)
                self.assertGreater(self.refused(answer, 429, "aguardar")["espera"], 0)

    async def test_interrupted_request_leaves_no_password_changed(self):
        code = await self.link(FABIO)
        with (
            patch("app.access.recovery.queue_mail", side_effect=asyncio.CancelledError),
            self.assertRaises(asyncio.CancelledError),
        ):
            await self.reset(code)
        self.assertEqual((await self.tab().post("/senha/consulta", codigo=code)).status_code, 200)
        self.assertNotIn(("password.reset", "succeeded"), self.trail(FABIO))


if __name__ == "__main__":
    unittest.main()
