"""A conta do começo ao fim, pelas rotas reais: a mesma pessoa, do convite à nova entrada depois da recuperação.

Os outros testes provam cada regra sozinha. Este prova que elas encaixam, na ordem em que uma pessoa as encontra.
"""

import unittest

import pyotp
from invitation_support import NEW_PASSWORD, PASSWORD
from mail_support import code_for
from session_support import ANA
from sqlalchemy import column, select, table
from test_recovery_routes import RouteRecoveryTestCase
from test_session_routes import ORDERS

from app.access.context import company_transaction, within_reach
from app.access.permissions import AccessDenied, Permission, Role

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


class TwoUnitsTests(RouteRecoveryTestCase):
    """O critério da entrega 4: duas pessoas, de unidades diferentes, veem conforme a permissão, e o acesso some.

    Os pedidos do Bling ainda não dizem a unidade. O recorte de dados é provado com uma tabela sintética; o que vem
    das rotas de verdade é a sessão, a recusa dos pedidos e o fim do acesso.
    """

    STOCK = table("synthetic_stock", column("id"), column("unit_id"))

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.query(
            "CREATE TABLE synthetic_stock (id integer PRIMARY KEY, unit_id uuid NOT NULL); "
            "GRANT SELECT ON synthetic_stock TO bling_ai_api"
        )
        self.addCleanup(self.query, "DROP TABLE synthetic_stock")

    async def join_by_link(self, owner, email: str, name: str, place: str):
        sent = await owner.post("/equipe/convites", email=email, perfil="seller", unidades=[place])
        self.assertEqual(sent.status_code, 201, sent.text)
        message = self.value("SELECT id FROM outgoing_emails WHERE invitation_id = %s", sent.json()["id"])
        body = {"codigo": await code_for(self.worker, message), "senha": PASSWORD}
        if name:
            body |= {"nome": name, "tipo": "primeiro_acesso"}
        else:
            body |= {"tipo": "conta_existente"}
        accepted = await self.tab().post("/convites/aceite", **body)
        self.assertEqual(accepted.json(), {"resultado": "aceito"})
        return await self.signed_in(self.person(email))

    async def stock(self, browser) -> list[int]:
        """O que uma consulta por unidade devolve para a pessoa desta sessão."""
        current = await self.read(browser.code)
        async with company_transaction(self.database, current.identity()) as operation:
            reach = within_reach(operation.access, Permission.VIEW_STOCK, self.STOCK.c.unit_id)
            rows = await operation.session.scalars(select(self.STOCK.c.id).where(reach).order_by(self.STOCK.c.id))
            return list(rows)

    async def test_two_people_in_different_units_until_one_loses_the_access(self):
        owner, _ = await self.enrolled(ANA)
        for name in ("Leste", "Oeste"):
            self.assertEqual((await owner.post("/equipe/unidades", nome=name)).status_code, 201)
        places = {item["nome"]: item["id"] for item in (await owner.get("/equipe/unidades")).json()}
        for number, name in enumerate(("Leste", "Leste", "Oeste", "Norte"), start=1):
            self.query("INSERT INTO synthetic_stock VALUES (%s, %s)", number, places[name])
        lia = await self.join_by_link(owner, "lia@demo.example", "Lia Exemplo", places["Leste"])
        otto = await self.join_by_link(owner, "otto@demo.example", "Otto Exemplo", places["Oeste"])

        # Cada um vê o seu, e só o seu. Os dois sentidos: uma recusa geral não provaria isolamento.
        self.assertEqual((await self.stock(lia), await self.stock(otto)), ([1, 2], [3]))
        self.assertEqual(await self.stock(owner), [1, 2, 3, 4])
        self.assertEqual((await owner.get("/sessao")).json()["unidades"], [])
        for browser, place in ((lia, "Leste"), (otto, "Oeste")):
            shown = (await browser.get("/sessao")).json()
            self.assertEqual((shown["empresa"]["perfil"], shown["unidades"]), ("seller", [place]))
            self.refused(await browser.get(ORDERS), 403, "sem_permissao")
            self.refused(await browser.get("/equipe/unidades"), 403, "sem_permissao")

        # A proprietária remove uma das pessoas. A sessão aberta acaba, e a da outra segue igual.
        person = self.person("lia@demo.example")
        version = (await owner.get(f"/equipe/pessoas/{person}")).json()["versao"]
        before = (await self.read(lia.code)).identity()
        gone = await owner.post(f"/equipe/pessoas/{person}/desligamento", versao=version)
        self.assertEqual(gone.status_code, 200, gone.text)
        self.refused(await lia.get("/sessao"), 401, "sessao_encerrada")
        with self.assertRaises(AccessDenied):
            async with company_transaction(self.database, before):  # nem uma operação que já tinha começado
                self.fail("a transação não deveria abrir")
        self.assertEqual(((await otto.get("/sessao")).status_code, await self.stock(otto)), (200, [3]))

        # A volta é um convite novo, em outra unidade. A sessão antiga continua encerrada.
        self.lose_the_wait()
        back = await self.join_by_link(owner, "lia@demo.example", "", places["Oeste"])
        self.assertEqual(await self.stock(back), [3])
        self.refused(await lia.get("/sessao"), 401, "sessao_encerrada")


if __name__ == "__main__":
    unittest.main()
