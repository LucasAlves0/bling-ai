"""Do banco vazio ao primeiro proprietário e à equipe, pelos comandos que a pessoa usa."""

import asyncio
import contextlib
import io
import re
import unittest
from collections.abc import Callable
from contextlib import ExitStack
from datetime import timedelta
from unittest.mock import patch

import psycopg
from access_support import ANA, REPARO, A, B
from factor_support import FactorTestCase
from invitation_support import DAY, NEW_PASSWORD, PASSWORD, SETTINGS, InvitationTestCase, sign_in
from mail_support import PUBLIC_URL, code_for
from support import PROJECT

import app.access.__main__ as people
from app.access import invitations
from app.access.invitations import State
from app.access.prompt import PromptRefused
from app.config import MigrationDatabase, WorkerDatabase
from ops import access as local
from ops.server import OpsError, connect

IARA, LIA = "iara@demo.example", "lia@demo.example"
LINK = re.compile(r"http://bling-ai\.localhost:8000/convite#([A-Za-z0-9_-]{43})\s")


class CommandTestCase(InvitationTestCase):
    """Os comandos reais, com a configuração do teste e a senha respondida no lugar do teclado."""

    async def run_command(
        self,
        module,
        *arguments: str,
        password: str = PASSWORD,
        code: Callable[[], str] | None = None,
        success: bool = True,
    ) -> str:
        output = io.StringIO()

        def typed(question: str) -> str:
            return code() if question.startswith("Código") else password

        with ExitStack() as stack:
            for target, value in (
                ("require_database_settings", self.settings),
                ("load_access_settings", lambda: SETTINGS),
            ):
                stack.enter_context(patch.object(module, target, value))
            if module is local:
                stack.enter_context(patch.object(local, "Server", lambda settings, _: self.server(MigrationDatabase)))
                stack.enter_context(patch.object(local, "ask_new_password", lambda: password))
            else:
                stack.enter_context(patch.object(people, "ask_password", typed))
            stack.enter_context(contextlib.redirect_stdout(output))
            try:
                await asyncio.to_thread(module.main, [*arguments])
            except SystemExit as exc:
                self.assertFalse(success, exc)
                self.assertNotIn(password, str(exc))
                return str(exc)
        self.assertTrue(success, output.getvalue())
        self.assertNotIn(password, output.getvalue())
        self.assertNotRegex(output.getvalue(), LINK)  # quem executa o comando não vê o link
        return output.getvalue() + await self.mailbox()

    async def mailbox(self) -> str:
        """Os links que o worker enviaria agora, para o teste os usar como a pessoa convidada."""
        waiting = "SELECT id FROM outgoing_emails WHERE closed_at IS NULL AND token_hash IS NULL ORDER BY id"
        codes = [await code_for(self.worker, message) for (message,) in self.query(waiting)]
        return "".join(f"{PUBLIC_URL}/convite#{code}\n" for code in codes)

    async def ops(self, *arguments: str, **options) -> str:
        return await self.run_command(local, "--project", PROJECT, *arguments, **options)

    async def as_person(self, email: str, *arguments: str, **options) -> str:
        return await self.run_command(people, "--login", email, *arguments, **options)

    def token(self, output: str) -> str:
        (token,) = LINK.findall(output)
        return token

    async def confirm(self, output: str, password: str = PASSWORD, name: str | None = "Pessoa Fictícia") -> State:
        return await invitations.accept(self.database, self.token(output), password, name)

    def without_owner(self, company=A) -> None:
        """Como uma empresa da versão anterior: a migração transforma todos em vendedores."""
        with psycopg.connect(**self.settings(MigrationDatabase).connection("teste")) as connection:
            connection.execute("ALTER TABLE company_memberships DISABLE TRIGGER USER")
            connection.execute("UPDATE company_memberships SET role = 'seller' WHERE company_id = %s", [company])
            connection.execute("ALTER TABLE company_memberships ENABLE TRIGGER USER")


class FromEmptyTests(CommandTestCase, FactorTestCase):
    """Do banco vazio à equipe, com o segundo fator que os perfis exigem."""

    async def asyncSetUp(self) -> None:
        self.database, self.worker = self.open(), self.open(WorkerDatabase)  # sem os dados de demonstração

    async def with_code(self, email: str, *arguments: str) -> str:
        output = await self.as_person(email, *arguments, code=lambda: self.code(self.person(email)))
        self.counter += 1
        return output

    async def test_from_an_empty_database_to_a_team(self):
        self.assertEqual(self.value("SELECT count(*) FROM companies"), 0)
        activation = await self.ops("create-company", "Loja Modelo (fictícia)", "--owner", "Dona@Demo.example")
        self.assertEqual(await self.confirm(activation, name="Dona Fictícia"), State.ACCEPTED)
        dona = "dona@demo.example"
        # O comando não mostra a chave do aplicativo: o cadastro é só pela página.
        refused = await self.as_person(dona, "create-unit", "Centro", success=False)
        self.assertIn("pela página", refused)
        await self.protected(self.person(dona))
        for name in ("Centro", "Norte"):
            await self.with_code(dona, "create-unit", name)
        for email, role, place in ((IARA, "gerente", "Centro"), (LIA, "vendedor", "Norte")):
            issued = await self.with_code(dona, "invite", email, "--role", role, "--unit", place)
            self.assertIn(email, await self.with_code(dona, "pending"))
            self.assertEqual(await self.confirm(issued), State.ACCEPTED)
        self.assertIn("Nenhum convite", await self.with_code(dona, "pending"))
        listed = await self.ops("companies")
        self.assertRegex(listed, r"[0-9a-f-]{36} · .* · com proprietário")
        self.assertIn("ACCESS_BLING_COMPANY", listed)
        self.assertEqual(
            self.query(
                "SELECT u.email, m.role, coalesce(string_agg(n.name, ','), '') FROM company_memberships m "
                "JOIN users u ON u.id = m.user_id LEFT JOIN unit_memberships um ON um.user_id = u.id "
                "LEFT JOIN units n ON n.id = um.unit_id GROUP BY 1, 2 ORDER BY 1"
            ),
            [(dona, "owner", ""), (IARA, "manager", "Centro"), (LIA, "seller", "Norte")],
        )
        self.assertEqual(
            [(action, outcome) for action, outcome, _ in self.events()],
            [
                ("company.created", "succeeded"),
                ("activation.issued", "succeeded"),
                ("activation.accepted", "succeeded"),
                ("membership.created", "succeeded"),
                *[("unit.created", "succeeded")] * 2,
                *[(kind, "succeeded") for kind in ("invitation.issued", "invitation.accepted", "membership.created")]
                * 2,
            ],
        )
        with self.assertLogs("app.access", "WARNING"):
            wrong = await self.as_person(dona, "pending", code=lambda: self.wrong(self.person(dona)), success=False)
        self.assertIn("Código", wrong)
        # Quem não administra não convida, nem pelo comando.
        with self.assertLogs("app.access", "WARNING"):
            refused = await self.as_person(LIA, "invite", "x@demo.example", "--role", "vendedor", success=False)
        self.assertIn("não tem permissão", refused)


class ActivationTests(CommandTestCase):
    async def test_company_with_an_owner_is_refused(self):
        for command in (("activate", REPARO, "--owner", IARA), ("reissue", REPARO), ("cancel", str(B))):
            with self.subTest(command=command):
                self.assertIn("já tem proprietário ativo", await self.ops(*command, success=False))
        self.assertIn("Já existe uma empresa", await self.ops("create-company", REPARO, "--owner", IARA, success=False))
        self.assertIn("não encontrada", await self.ops("activate", "Outra", "--owner", IARA, success=False))
        self.assertEqual(self.value("SELECT count(*) FROM invitations"), 0)

    async def test_old_company_promotes_who_was_already_registered(self):
        self.without_owner()
        self.query("DELETE FROM user_credentials WHERE user_id = %s", ANA)
        self.assertRegex(await self.ops("companies"), f"{A} · .* · sem ativação")
        people_before = self.value("SELECT count(*) FROM users")
        issued = await self.ops("activate", str(A), "--owner", "ana@demo.example")
        self.assertIn("ativação pendente", await self.ops("companies"))
        self.assertEqual(await self.confirm(issued, NEW_PASSWORD), State.ACCEPTED)
        self.assertEqual(self.link(ANA)[:2], ("owner", True))
        self.assertEqual(self.value("SELECT count(*) FROM users"), people_before)
        self.assertEqual(self.value("SELECT name FROM users WHERE id = %s", ANA), "Ana Exemplo")
        self.assertEqual(self.events(ANA), [("membership.changed", "succeeded", ANA)])

    async def test_owner_with_an_account_confirms_the_current_password(self):
        self.without_owner()
        issued = await self.ops("activate", str(A), "--owner", "davi@demo.example")
        with self.assertLogs("app.access", "WARNING"):
            self.assertEqual(await self.confirm(issued, NEW_PASSWORD), State.REFUSED)
        self.assertEqual(await self.confirm(issued, PASSWORD, None), State.ACCEPTED)

    async def test_one_pending_activation_reissue_and_cancel(self):
        self.without_owner()
        first = await self.ops("activate", str(A), "--owner", IARA)
        self.assertIn("Já existe uma ativação", await self.ops("activate", str(A), "--owner", LIA, success=False))
        second = await self.ops("reissue", str(A))
        self.assertEqual(await self.confirm(first), State.CANCELLED)
        self.assertIn("Ativação cancelada", await self.ops("cancel", str(A)))
        self.assertEqual(await self.confirm(second), State.CANCELLED)
        for command in ("cancel", "reissue"):
            self.assertIn("Não há ativação", await self.ops(command, str(A), success=False))
        third = await self.ops("activate", str(A), "--owner", LIA)
        self.query(
            "UPDATE invitations SET created_at = now() - interval '2 days', expires_at = now() WHERE status = 'pending'"
        )
        self.assertIn("ativação vencida", await self.ops("companies"))
        self.assertEqual(await self.confirm(third), State.EXPIRED)
        fourth = await self.ops("activate", str(A), "--owner", LIA)
        self.assertEqual(await self.confirm(fourth), State.ACCEPTED)
        self.assertEqual(
            [action for action, *_ in self.events()],
            [f"activation.{name}" for name in ("issued", "reissued", "cancelled", "issued", "issued", "accepted")]
            + ["membership.created"],
        )
        self.assertEqual(
            self.value("SELECT DISTINCT recorded_by FROM audit_events WHERE actor_id IS NULL"), "bling_ai_migracao"
        )

    async def test_lifetime_of_each_link(self):
        self.without_owner()
        await self.ops("activate", str(A), "--owner", IARA)
        await self.as_person("davi@demo.example", "invite", LIA, "--role", "vendedor", "--unit", "Sul")
        # Pelo perfil: o identificador vem do relógio, e entre duas conexões a ordem dele não é garantida.
        self.assertEqual(
            self.query("SELECT role, expires_at - created_at FROM invitations ORDER BY role"),
            [("owner", timedelta(hours=24)), ("seller", timedelta(hours=72))],
        )

    async def test_two_commands_at_once_issue_one_activation(self):
        self.without_owner()

        def activate(email: str):
            with connect(self.settings(MigrationDatabase)) as connection:
                return local.activate(connection, str(A), email, DAY)

        results = await asyncio.gather(
            *(asyncio.to_thread(activate, email) for email in (IARA, LIA)), return_exceptions=True
        )
        self.assertEqual(sum(isinstance(result, OpsError) for result in results), 1)
        self.assertEqual(self.value("SELECT count(*) FROM invitations"), 1)

    async def test_two_first_owners_at_once(self):
        """O mesmo link duas vezes e, sem o índice que o impede, dois links válidos ao mesmo tempo."""
        owners = "SELECT count(*) FROM company_memberships WHERE role = 'owner' AND company_id = %s"
        self.without_owner()
        issued = await self.ops("activate", str(A), "--owner", IARA)
        with self.assertLogs("app.access", "WARNING"), self.meet_before_finishing():
            results = await asyncio.gather(self.confirm(issued), self.confirm(issued))
        self.assertEqual((sorted(results), self.value(owners, A)), ([State.ACCEPTED, State.USED], 1))

        self.without_owner()
        self.query("DROP INDEX uq_invitations_one_activation")
        links = []
        for email in (LIA, "rui@demo.example"):
            with connect(self.settings(MigrationDatabase)) as connection:
                issued = local._issue(connection, A, email, DAY)
            links.append(await self.mailed(issued))
        with self.assertLogs("app.access", "WARNING"), self.meet_before_finishing():
            results = await asyncio.gather(*(self.accept(link) for link in links))
        self.assertEqual((sorted(results), self.value(owners, A)), ([State.ACCEPTED, State.WITHDRAWN], 1))

    async def test_owner_who_appears_before_the_acceptance(self):
        self.without_owner()
        issued = await self.ops("activate", str(A), "--owner", IARA)
        self.query("UPDATE company_memberships SET role = 'owner' WHERE user_id = %s", ANA)
        self.assertEqual(await self.confirm(issued), State.WITHDRAWN)
        self.assertIsNone(self.person(IARA))


class FirstPasswordTests(CommandTestCase):
    async def test_old_record_of_two_companies(self):
        """O caminho para quem o convite comum recusa: senha digitada no computador do banco."""
        self.query("DELETE FROM user_credentials; UPDATE users SET email_verified_at = NULL")
        shown = await self.ops("first-password", "fabio@demo.example", password=NEW_PASSWORD)
        self.assertIn("Cadastro de Fábio Exemplo, em: Casa do Reparo", shown)
        fabio = await sign_in(self.database, "fabio@demo.example", NEW_PASSWORD)
        self.assertEqual(
            self.query("SELECT company_id, action FROM audit_events ORDER BY company_id"),
            [(company, "account.activated") for company in sorted((A, B))],
        )
        self.assertEqual(self.link(fabio)[0], "seller")  # não muda perfil nem unidades
        # Quem digitou a senha pode não ser quem lê o e-mail: falta comprovar.
        self.assertIsNone(self.value("SELECT email_verified_at FROM users WHERE id = %s", fabio))
        blocked = await self.as_person("fabio@demo.example", "pending", password=NEW_PASSWORD, success=False)
        self.assertIn("Confirme o e-mail", blocked)

    async def test_it_never_replaces_a_password_or_undoes_a_block(self):
        for email, reason in (
            ("ana@demo.example", "já tem senha"),
            ("carla@demo.example", "bloqueada"),
            (IARA, "Não há cadastro"),
            ("sem-arroba", "formato válido"),
        ):
            with self.subTest(email=email):
                self.assertIn(reason, await self.ops("first-password", email, success=False))
        self.assertIn(
            "15 caracteres", await self.ops("first-password", "gabi@demo.example", password="curta", success=False)
        )
        self.assertEqual(await sign_in(self.database, "ana@demo.example", PASSWORD), ANA)


class PeopleCommandTests(CommandTestCase):
    async def test_cancel_reissue_and_choice_of_company(self):
        ana = "ana@demo.example"
        first = await self.as_person(ana, "invite", IARA, "--role", "gerente", "--unit", "Norte", "--unit", "Centro")
        shown = await self.as_person(ana, "pending")
        self.assertRegex(shown, "gerente · Centro, Norte · vale até .* · envio aguardando o worker")
        self.query("UPDATE units SET deactivated_at = now() WHERE name = 'Norte'")
        self.assertIn("não vale mais", await self.as_person(ana, "pending"))
        self.query("UPDATE units SET deactivated_at = NULL WHERE name = 'Norte'")
        second = await self.as_person(ana, "reissue", IARA)
        self.assertNotEqual(self.token(first), self.token(second))
        self.assertIn("cancelado", await self.as_person(ana, "cancel", IARA))
        both = await self.as_person("fabio@demo.example", "pending", success=False)
        self.assertRegex(both, "--company:\n  Casa do Reparo.*\n  Peças Aurora")
        # Cada comando abriu uma sessão de verdade e a encerrou.
        self.assertEqual(self.query("SELECT DISTINCT end_reason FROM sessions"), [("signed_out",)])
        # Vendedor em uma, gerente na outra: identificado, mas sem permissão em nenhuma.
        chosen = await self.as_person("fabio@demo.example", "--company", REPARO, "pending", success=False)
        self.assertIn("não tem permissão", chosen)

    async def test_wrong_password_and_missing_things_are_explained(self):
        ana = "ana@demo.example"
        for email in (ana, "ninguem@demo.example"):
            self.assertEqual(
                await self.as_person(email, "pending", password="errada", success=False), "E-mail ou senha incorretos."
            )
        with self.assertLogs("app.access", "WARNING"):
            self.assertIn(
                "Sul", await self.as_person(ana, "invite", IARA, "--role", "vendedor", "--unit", "Sul", success=False)
            )
            self.assertIn("Já existe", await self.as_person(ana, "create-unit", "Norte", success=False))

    async def test_password_is_only_asked_in_a_terminal(self):
        with patch("sys.stdin", io.StringIO("senha pela entrada\n")), self.assertRaisesRegex(PromptRefused, "terminal"):
            people.ask_password("Senha")

    def test_the_server_is_checked_before_anything(self):
        refused = self.assertRaisesRegex(SystemExit, "não está em execução")
        with patch.object(local, "require_database_settings", self.settings), refused:
            local.main(["--project", "projeto-inexistente", "companies"])


if __name__ == "__main__":
    unittest.main()
