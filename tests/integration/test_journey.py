"""A conta do começo ao fim, pelas rotas reais: a mesma pessoa, do convite à nova entrada depois da recuperação.

Os outros testes provam cada regra sozinha. Este prova que elas encaixam, na ordem em que uma pessoa as encontra.
"""

import unittest

import pyotp
from invitation_support import NEW_PASSWORD, PASSWORD
from mail_support import code_for
from session_support import ANA
from test_recovery_routes import RouteRecoveryTestCase
from test_session_routes import ORDERS

from app.access.permissions import Role

IARA = "iara@demo.example"


class JourneyTests(RouteRecoveryTestCase):
    async def test_from_the_invitation_to_a_new_entry_after_the_recovery(self):
        # Convite, com o link indo só para o endereço convidado, e senha.
        issued = await self.issue(IARA, Role.ADMIN)
        tab = self.tab()
        weak = {"codigo": issued.token, "tipo": "primeiro_acesso", "nome": "Iara Exemplo"}
        refused = await tab.post("/convites/aceite", **weak, senha="Dragon!2024 !!!!")
        self.assertEqual(refused.status_code, 422)
        self.assertIn("muito usada", refused.json()["detail"])
        self.assertEqual((await tab.post("/convites/aceite", **weak, senha=PASSWORD)).json(), {"resultado": "aceito"})
        iara = self.person(IARA)
        self.assertIsNotNone(self.value("SELECT email_verified_at FROM users WHERE id = %s", iara))

        # Primeira entrada: administradores cadastram o segundo fator antes de qualquer dado.
        browser, shown = await self.enrolled(iara)
        phone = pyotp.TOTP(shown["chave"])
        self.assertEqual((await browser.get("/sessao")).json()["empresa"]["perfil"], "admin")

        # Sair, entrar com o fator e trocar a senha de dentro.
        self.assertEqual((await browser.post("/sessao/saida")).status_code, 200)
        self.refused(await browser.get("/sessao"), 401, "sem_sessao")
        browser = await self.signed_in(iara)
        self.refused(await browser.get(ORDERS), 403, "segundo_fator")
        await browser.post("/sessao/fator", codigo=phone.generate_otp(self.counter))
        self.counter += 1
        body = {"senha": PASSWORD, "nova_senha": NEW_PASSWORD, "codigo": phone.generate_otp(self.counter)}
        self.assertTrue((await browser.post("/sessao/senha", **body)).json()["trocada"])
        self.counter += 1

        # Uma mudança de perfil encerra a sessão na hora, sem esperar a pessoa sair.
        self.query("UPDATE company_memberships SET role = 'seller' WHERE user_id = %s", iara)
        self.refused(await browser.get("/sessao"), 401, "sessao_encerrada")

        # Esqueceu a senha: link do e-mail mais o aplicativo. Nada disso a coloca para dentro.
        last = "outra frase fictícia 3"
        self.assertEqual((await self.tab().post("/senha/recuperacao", email=IARA)).status_code, 202)
        message = self.value("SELECT id FROM outgoing_emails WHERE kind = 'reset' AND closed_at IS NULL")
        reset = {"codigo": await code_for(self.worker, message), "nova_senha": last}
        tab = self.tab()
        self.refused(await tab.post("/senha/redefinicao", **reset), 403, "segundo_fator")
        done = await tab.post("/senha/redefinicao", **reset, codigo_autenticador=phone.generate_otp(self.counter))
        self.assertEqual((done.status_code, tab.code), (200, ""))
        self.counter += 1

        # Nova entrada, só com a senha nova, e o acesso que ela tem agora.
        self.lose_the_wait()
        for old in (PASSWORD, NEW_PASSWORD):
            self.refused(await self.tab().post("/sessao", email=IARA, senha=old), 401, "senha_recusada")
            self.lose_the_wait()
        browser = self.tab()
        answer = await browser.post("/sessao", email=IARA, senha=last)
        self.assertEqual(answer.json(), {"etapa": "segundo_fator"})  # vendedora, mas com o fator ativo
        await browser.post("/sessao/fator", codigo=phone.generate_otp(self.counter))
        self.assertEqual((await browser.get("/sessao")).json()["empresa"]["perfil"], "seller")

        trail = [action for action, outcome in self.trail(iara) if outcome == "succeeded"]
        for action in ("factor.enabled", "session.closed", "password.changed", "session.revoked", "password.reset"):
            self.assertIn(action, trail)
        self.assertEqual((await self.signed_in(ANA)).code == "", False)  # quem não tem relação continua entrando


if __name__ == "__main__":
    unittest.main()
