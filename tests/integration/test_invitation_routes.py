"""As rotas do convite, do pedido HTTP ao PostgreSQL, e o que não pode aparecer em nenhum lugar."""

import io
import json
import logging
import traceback
import unittest
from unittest.mock import patch

import httpx
from access_support import ANA, HUGO, identity
from invitation_support import NEW_PASSWORD, PASSWORD, WRONG, InvitationTestCase

from app.access import invitations, passwords
from app.access.permissions import Role
from app.main import app

IARA = "iara@demo.example"


class RouteTestCase(InvitationTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        app.state.database = self.database
        self.addCleanup(setattr, app.state, "database", None)
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000")
        self.addAsyncCleanup(self.http.aclose)

    async def post(self, path: str, status: int, **body) -> dict:
        response = await self.http.post(f"/convites/{path}", json=body)
        self.assertEqual(response.status_code, status, response.text)
        self.headers = response.headers
        return response.json()

    async def confirm(self, issued, status: int, password: str = NEW_PASSWORD, name: str | None = "Iara Exemplo"):
        extra = {"tipo": "conta_existente"} if name is None else {"tipo": "primeiro_acesso", "nome": name}
        return await self.post("aceite", status, codigo=issued.token, senha=password, **extra)


class AcceptanceRouteTests(RouteTestCase):
    async def test_first_access(self):
        issued = await self.issue(IARA, Role.MANAGER, ["Norte", "Centro"])
        shown = await self.post("consulta", 200, codigo=issued.token)
        self.assertEqual(
            {key: value for key, value in shown.items() if key != "valido_ate"},
            {
                "empresa": "Peças Aurora (fictícia)",
                "perfil": "manager",
                "unidades": ["Centro", "Norte"],
                "email": IARA,
            },
        )
        accepted = await self.confirm(issued, 200, name="  Iara Exemplo ")
        # Aceitar não autentica: nada de sessão, cookie ou identificador.
        self.assertEqual(accepted, {"resultado": "aceito"})
        self.assertNotIn("set-cookie", self.headers)
        self.assertEqual(self.value("SELECT name FROM users WHERE email = %s", IARA), "Iara Exemplo")
        self.assertIn("já foi utilizado", (await self.confirm(issued, 410))["detail"])

    async def test_existing_account(self):
        issued = await self.issue("davi@demo.example")
        self.assertNotIn("conta", str(await self.post("consulta", 200, codigo=issued.token)))
        refused = await self.confirm(issued, 403, WRONG, None)
        self.assertEqual(refused, await self.confirm(issued, 403, NEW_PASSWORD, "Outra Pessoa"))
        self.query("UPDATE password_attempts SET failures = 2, blocked_until = now() + interval '40 seconds'")
        self.assertIn("Espere", (await self.confirm(issued, 429, PASSWORD, None))["detail"])
        self.assertTrue(30 <= int(self.headers["retry-after"]) <= 40)
        self.forget_the_wait()
        await self.confirm(issued, 200, PASSWORD, None)

    async def test_each_refusal_is_explained(self):
        for token in ("x", "A" * 43):
            self.assertIn("não é válido", (await self.post("consulta", 404, codigo=token))["detail"])
        expired = await self.issue(IARA)
        self.expire(expired)
        self.assertIn("venceu", (await self.post("consulta", 410, codigo=expired.token))["detail"])
        cancelled = await self.issue(IARA)
        await invitations.cancel(self.database, identity(ANA), IARA)
        self.assertIn("cancelado", (await self.confirm(cancelled, 410))["detail"])
        withdrawn = await self.issue(IARA, actor=HUGO)
        self.query("UPDATE company_memberships SET role = 'seller' WHERE user_id = %s", HUGO)
        self.assertIn("não vale mais", (await self.post("consulta", 410, codigo=withdrawn.token))["detail"])

    async def test_fields(self):
        issued = await self.issue(IARA)
        self.assertIn("15 caracteres", (await self.confirm(issued, 422, "curta"))["detail"])
        self.assertIn("muito usada", (await self.confirm(issued, 422, "Senha!123456789"))["detail"])
        self.assertIn("nome", (await self.confirm(issued, 422, name="Iara\u0000Exemplo"))["detail"])
        # Metade de um símbolo, que não existe em UTF-8, no nome e na senha.
        for field in ("nome", "senha"):
            body = {"codigo": issued.token, "tipo": "primeiro_acesso", "nome": "Iara", "senha": NEW_PASSWORD}
            broken = json.dumps({**body, field: "metade \ud800 de um símbolo"})
            answer = await self.http.post(
                "/convites/aceite", content=broken, headers={"content-type": "application/json"}
            )
            self.assertEqual(answer.status_code, 422, answer.text)
        await self.confirm(issued, 422, name=" x ")
        await self.confirm(issued, 422, name="x" * 121)
        await self.post("aceite", 422, codigo=issued.token, senha=NEW_PASSWORD, tipo="administrador")
        with patch.object(passwords, "_in_use", 1000):
            await self.confirm(issued, 503)
        # Um campo a mais não dá poder a ninguém: perfil, empresa e unidade são os do convite.
        await self.post(
            "aceite",
            200,
            codigo=issued.token,
            senha=NEW_PASSWORD,
            tipo="primeiro_acesso",
            nome="Iara",
            perfil="owner",
            user_id=str(ANA),
        )
        self.assertEqual(self.link(self.person(IARA)), ("seller", True, False, False, ["Norte"]))

    async def test_two_companies_at_once_ask_to_try_again(self):
        issued = await self.issue(IARA)
        with patch("app.routers.invitations.accept", return_value=invitations.State.CONFLICT):
            self.assertIn("Tente de novo", (await self.confirm(issued, 409))["detail"])


class SecretTests(RouteTestCase):
    async def test_nothing_secret_is_logged_or_answered(self):
        stream, answers = io.StringIO(), []
        handler = logging.StreamHandler(stream)
        root = logging.getLogger()
        loggers = [root, *(logging.getLogger(name) for name in ("uvicorn.error", "app.access"))]
        for logger in loggers:
            logger.addHandler(handler)
            self.addCleanup(logger.removeHandler, handler)
            self.addCleanup(logger.setLevel, logger.level)
            logger.setLevel(logging.DEBUG)

        issued = await self.issue("davi@demo.example")
        answers.append(await self.post("consulta", 200, codigo=issued.token))
        answers.append(await self.confirm(issued, 403, WRONG, None))
        answers.append(await self.confirm(issued, 422, "curta-demais"))
        self.query("ALTER TABLE unit_memberships ADD CONSTRAINT quebra CHECK (unit_id IS NULL) NOT VALID")
        answers.append(await self.confirm(issued, 500, PASSWORD, None))  # o banco recusa no meio
        self.forget_the_wait()
        broken = patch.object(passwords, "verify_password", side_effect=RuntimeError("falha inesperada"))
        with broken, self.assertRaises(RuntimeError) as caught:
            await self.confirm(issued, 500, PASSWORD, None)
        shown = stream.getvalue() + str(answers) + "".join(traceback.format_exception(caught.exception))
        self.assertIn("ocorrencia=", shown)
        stored = [value for row in self.query("SELECT password_hash FROM user_credentials") for value in row]
        for secret in (issued.token, issued.token[:20], PASSWORD, WRONG, "curta-demais", *stored):
            self.assertNotIn(secret, shown)
        self.assertNotIn("davi@", stream.getvalue())
        trail = str(self.query("SELECT audit_events::text FROM audit_events"))
        for secret in (issued.token, "davi", PASSWORD, "$argon2"):
            self.assertNotIn(secret, trail)


if __name__ == "__main__":
    unittest.main()
