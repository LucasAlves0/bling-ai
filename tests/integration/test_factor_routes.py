"""O segundo fator pelas rotas reais, do cookie ao banco: o que cada etapa alcança e o que a resposta mostra."""

import unittest
import uuid
from unittest.mock import patch

import pyotp
from app_support import app
from factor_support import FactorTestCase
from invitation_support import PASSWORD, SETTINGS
from session_support import ANA, FABIO, A
from test_session_routes import ORDERS, Browser, SessionRouteTestCase

from app.access.permissions import Role
from app.config import AccessSettings, MigrationDatabase
from ops import factors as local
from ops.server import connect

CHANGES = ("cadastro", "codigos", "codigos/guardados", "remocao")


class FactorRouteTests(SessionRouteTestCase, FactorTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.use(SETTINGS)

    def use(self, settings: AccessSettings) -> None:
        settings = settings.model_copy(update={"bling_company": A})
        for target, name in ((app.state, "access"), (app.state.guard, "_settings")):
            changed = patch.object(target, name, settings)
            changed.start()
            self.addCleanup(changed.stop)

    async def enrolled(self, person: uuid.UUID = ANA) -> tuple[Browser, dict]:
        browser = await self.signed_in(person)
        shown = await browser.post("/sessao/fator/cadastro")
        self.assertEqual(shown.status_code, 200, shown.text)
        done = await browser.post("/sessao/fator/ativacao", codigo=self.code(person, pending=True))
        self.assertEqual(done.status_code, 200, done.text)
        self.counter += 1
        return browser, {**shown.json(), **done.json()}

    async def test_owner_enrolls_and_only_then_reaches_the_orders(self):
        browser = await self.signed_in(ANA)
        view = (await browser.get("/sessao")).json()
        self.assertEqual((view["etapa"], view["empresas"], view["empresa"]), ("cadastro_fator", [], None))
        self.refused(await browser.get(ORDERS), 403, "cadastrar_fator")
        self.refused(await browser.post("/sessao/empresa", empresa=str(A)), 403, "cadastrar_fator")
        shown = await browser.post("/sessao/fator/cadastro")
        self.assertEqual(shown.headers["cache-control"], "no-store")
        with self.assertNoLogs("app.access", "WARNING"):
            self.refused(await browser.post("/sessao/fator/ativacao", codigo="12"), 403, "codigo_recusado")
        before = browser.code
        code = pyotp.TOTP(shown.json()["chave"]).generate_otp(self.counter)
        done = await browser.post("/sessao/fator/ativacao", codigo=code)
        self.assertEqual((done.json()["etapa"], len(done.json()["codigos"])), ("pronta", 10))
        self.assertNotEqual(browser.code, before)
        view = (await browser.get("/sessao")).json()
        self.assertEqual(
            view["fator"], {"ativo": True, "obrigatorio": True, "codigos_restantes": 10, "codigos_guardados": False}
        )
        self.assertIsNone(view["impedimento"])
        self.assertEqual((await browser.post("/sessao/fator/codigos/guardados")).json(), {"resultado": "registrado"})
        self.assertTrue((await browser.get("/sessao")).json()["fator"]["codigos_guardados"])

    async def test_password_alone_reaches_nothing(self):
        await self.enrolled()
        browser = await self.signed_in(ANA)
        view = (await browser.get("/sessao")).json()
        self.assertEqual((view["etapa"], view["empresas"]), ("segundo_fator", []))
        self.refused(await browser.get(ORDERS), 403, "segundo_fator")
        for change in CHANGES:
            self.refused(await browser.post(f"/sessao/fator/{change}"), 403, "segundo_fator")
        self.refused(await browser.post("/sessao/confirmacao", senha=PASSWORD), 403, "segundo_fator")
        with self.assertLogs("app.access", "WARNING"):
            self.refused(await browser.post("/sessao/fator", codigo=self.wrong(ANA)), 403, "codigo_recusado")
        right = self.code(ANA)
        self.assertEqual((await browser.post("/sessao/fator", codigo=right)).json(), {"etapa": "pronta"})
        other = await self.signed_in(ANA)
        self.assertIn(
            "já foi usado",
            self.refused(await other.post("/sessao/fator", codigo=right), 403, "codigo_recusado")["detail"],
        )
        # Sair continua possível em qualquer etapa.
        self.assertEqual((await other.post("/sessao/saida")).json(), {"resultado": "encerrada"})

    async def test_confirming_takes_the_password_and_the_code_together(self):
        browser, _ = await self.enrolled()
        answer = await browser.post("/sessao/confirmacao", senha=PASSWORD, codigo=self.code(ANA))
        self.assertEqual((answer.status_code, answer.json()), (200, {"etapa": "pronta"}))
        self.counter += 1
        with self.assertLogs("app.access", "WARNING"):
            answer = await browser.post("/sessao/confirmacao", senha=PASSWORD, codigo=self.wrong(ANA))
        # A senha foi aceita, e a sessão nova espera o código: a resposta traz o cookie dela.
        self.assertEqual(answer.json(), {"etapa": "segundo_fator"})
        self.assertEqual((await browser.get("/sessao")).json()["etapa"], "segundo_fator")

    async def test_old_proof_and_obligation_are_explained(self):
        browser, _ = await self.enrolled()
        self.refused(await browser.post("/sessao/fator/remocao"), 409, "nao_se_aplica")
        self.age(browser.code, total=11)
        for change in ("cadastro", "codigos", "remocao"):
            self.refused(await browser.post(f"/sessao/fator/{change}"), 403, "confirmar_senha")

    async def test_seller_turns_it_on_and_off(self):
        self.query(
            "UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s AND role = 'manager'", FABIO
        )
        self.backdate_links()
        browser, _ = await self.enrolled(FABIO)
        self.assertEqual((await browser.post("/sessao/fator/remocao")).json(), {"etapa": "pronta"})
        self.assertFalse((await browser.get("/sessao")).json()["fator"]["ativo"])

    async def test_without_the_key_the_answer_is_safe(self):
        await self.enrolled()
        browser = await self.signed_in(ANA)
        self.use(AccessSettings(_env_file=None))
        with self.assertLogs("app.access", "ERROR") as logs:
            body = self.refused(await browser.post("/sessao/fator", codigo=self.code(ANA)), 503, "indisponivel")
        self.assertNotIn("ACCESS_FACTOR_KEYS", body["detail"])  # é assunto de quem opera, e está no log
        self.assertIn("ACCESS_FACTOR_KEYS", "".join(logs.output))

    async def test_no_secret_in_the_logs(self):
        with self.assertLogs("app", "DEBUG") as logs:
            _, shown = await self.enrolled()
            browser = await self.signed_in(ANA)
            used = self.code(ANA)
            await browser.post("/sessao/fator", codigo=self.wrong(ANA))
            await browser.post("/sessao/fator", codigo=used)
        text = "".join(logs.output)
        for secret in (shown["chave"], used, *shown["codigos"], browser.code):
            self.assertNotIn(secret, text)

    async def test_invitation_of_who_has_the_factor(self):
        """Fábio aceita voltar para A pela página do convite, que pede o código do aplicativo."""
        await self.enrolled(FABIO)
        self.query(
            "UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s AND company_id = %s", FABIO, A
        )
        invited = await self.issue(self.email(FABIO), Role.SELLER)
        body = {"codigo": invited.token, "tipo": "conta_existente", "senha": PASSWORD}
        browser = self.tab()
        with self.assertLogs("app.access", "WARNING"):
            self.refused(await browser.post("/convites/aceite", **body), 403, "segundo_fator")
            wrong = {**body, "codigo_autenticador": self.wrong(FABIO)}
            self.refused(await browser.post("/convites/aceite", **wrong), 403, "segundo_fator")
        done = await browser.post("/convites/aceite", **body, codigo_autenticador=self.code(FABIO))
        self.assertEqual(done.status_code, 200, done.text)
        self.assertTrue(self.link(FABIO)[1])

    async def test_operator_proves_that_a_stored_key_still_opens(self):
        await self.enrolled()
        with connect(self.settings(MigrationDatabase)) as connection:
            self.assertEqual(local.check(connection, SETTINGS.keys()), {1: (1, 1)})
            with self.assertLogs("app.access", "ERROR"):
                self.assertEqual(local.check(connection, AccessSettings(_env_file=None).keys()), {1: (1, 0)})
        self.assertRegex(local.new_key(SETTINGS.keys()), r"^2:[\w-]{43}=$")


if __name__ == "__main__":
    unittest.main()
