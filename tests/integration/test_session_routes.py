"""Do cookie ao banco, pelas rotas reais: entrar, escolher, confirmar, sair, e quem alcança o quê.

Aqui nada da sessão é simulado. O Bling e o modelo, sim.
"""

import asyncio
import inspect
import re
import unittest
import uuid
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import httpx
from access_support import BRUNO, DAVI, HUGO
from app_support import BASE, CALLBACK_BASE, app
from bling_support import CODE, ISSUER, FakeBling
from cryptography.fernet import Fernet
from invitation_support import PASSWORD, WRONG
from mail_support import code_for
from session_support import ANA, FABIO, SETTINGS, A, B, SessionTestCase, approve, context_of

from app import bling_mcp
from app.access import passwords
from app.access.capabilities import NO_UNITS_YET
from app.access.sessions import Step
from app.access.tokens import hash_token
from app.assistant.catalog import CATALOG
from app.bling_mcp import BlingConnections
from app.chat_model import LIST_ORDERS, Configured, ToolProposal
from app.config import BlingSettings
from app.database.errors import DatabaseUnavailable
from app.http_security import CONTEXT_HEADER, SESSION_COOKIE
from app.integrations.storage import DatabaseConnections
from app.sales_orders import SalesOrdersPage

SETTINGS_BLING = BlingSettings(_env_file=None, token_keys=f"1:{Fernet.generate_key().decode()}")
COOKIE = re.compile(rf"{SESSION_COOKIE}=([\w-]{{43}}); HttpOnly; Path=/; SameSite=lax; Secure")
ORDERS = "/pedidos/vendas?data_inicial=2026-12-01&data_final=2026-12-02"


class Browser:
    """Uma aba: guarda o último cookie recebido, como o navegador faria, e diz de onde vem o pedido."""

    def __init__(self, http: httpx.AsyncClient, code: str = "") -> None:
        self.http, self.code = http, code

    async def send(self, method: str, path: str, body: dict | None = None, **headers) -> httpx.Response:
        sent = {"origin": BASE, "sec-fetch-site": "same-origin", CONTEXT_HEADER: context_of(self.code), **headers}
        if self.code:
            sent["cookie"] = f"{SESSION_COOKIE}={self.code}"
        response = await self.http.request(method, path, json=body, headers=sent)
        if header := response.headers.get("set-cookie"):
            found = COOKIE.fullmatch(header)
            self.code = found[1] if found else ""
        return response

    async def upload(self, path: str, content, **headers) -> httpx.Response:
        """Um corpo que não é JSON; `content` pode ser um gerador, sem o tamanho declarado."""
        cookie = f"{SESSION_COOKIE}={self.code}"
        known = {"origin": BASE, "sec-fetch-site": "same-origin", CONTEXT_HEADER: context_of(self.code)}
        sent = {**known, "cookie": cookie, **headers}
        return await self.http.request("POST", path, content=content, headers=sent)

    async def get(self, path: str) -> httpx.Response:
        return await self.send("GET", path)

    async def post(self, path: str, **body) -> httpx.Response:
        return await self.send("POST", path, body)


class SessionRouteTestCase(SessionTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        store = DatabaseConnections(lambda: self.database, SETTINGS, SETTINGS_BLING.keys())
        self.connections = BlingConnections(SETTINGS_BLING, store)
        self.addAsyncCleanup(self.connections.close)
        for name, value in (("database", self.database), ("bling", self.connections)):
            changed = patch.object(app.state, name, value)
            changed.start()
            self.addCleanup(changed.stop)
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url=BASE)
        self.addAsyncCleanup(self.http.aclose)

    def tab(self, code: str = "") -> Browser:
        return Browser(self.http, code)

    async def signed_in(self, person=ANA, company=None) -> Browser:
        browser = self.tab()
        answer = await browser.post("/sessao", email=self.email(person), senha=PASSWORD)
        self.assertEqual(answer.status_code, 200, answer.text)
        if company is not None and answer.json()["etapa"] == "empresa":
            self.assertEqual((await browser.post("/sessao/empresa", empresa=str(company))).status_code, 200)
        return browser

    def refused(self, answer: httpx.Response, status_code: int, reason: str) -> dict:
        body = answer.json()
        self.assertEqual((answer.status_code, body.get("motivo")), (status_code, reason), body)
        self.assertNotIn("set-cookie", answer.headers)
        return body


class EnteringTests(SessionRouteTestCase):
    async def test_owner_enters_and_sees_who_they_are(self):
        browser = self.tab()
        self.refused(await browser.get("/sessao"), 401, "sem_sessao")
        answer = await browser.post("/sessao", email=" ANA@demo.example ", senha=PASSWORD)
        self.assertEqual((answer.status_code, answer.json()), (200, {"etapa": "pronta"}))
        self.assertEqual(answer.headers["cache-control"], "no-store")
        # Nem o código, nem a senha, nem o hash aparecem fora do cookie.
        for secret in (browser.code, PASSWORD, hash_token(browser.code).hex()):
            self.assertNotIn(secret, answer.text)
        view = (await browser.get("/sessao")).json()
        self.assertEqual((view["etapa"], view["email"], view["impedimento"]), ("pronta", "ana@demo.example", None))
        company = {"id": str(A), "nome": "Peças Aurora (fictícia)", "perfil": "owner"}
        self.assertEqual((view["empresa"], view["empresas"]), (company, [company]))

    async def test_person_in_two_companies_chooses_and_changes(self):
        browser = await self.signed_in(FABIO)
        view = (await browser.get("/sessao")).json()
        self.assertEqual((view["etapa"], view["empresa"]), ("empresa", None))
        self.assertEqual({(c["id"], c["perfil"]) for c in view["empresas"]}, {(str(A), "seller"), (str(B), "manager")})
        self.refused(await browser.get(ORDERS), 403, "escolher_empresa")
        seen = [browser.code]
        for company in (A, B, A):
            answer = await browser.post("/sessao/empresa", empresa=str(company))
            self.assertEqual(answer.json(), {"etapa": "pronta"})
            self.assertEqual((await browser.get("/sessao")).json()["empresa"]["id"], str(company))
            self.assertNotIn(browser.code, seen)
            seen.append(browser.code)
        for old in seen[:-1]:
            self.refused(await self.tab(old).get("/sessao"), 401, "sem_sessao")

    async def test_choice_does_not_tell_which_companies_exist(self):
        browser = await self.signed_in(ANA)
        answers = [await browser.post("/sessao/empresa", empresa=str(company)) for company in (B, uuid.uuid4())]
        self.assertEqual(*[self.refused(answer, 403, "sem_permissao") for answer in answers])
        self.assertEqual((await browser.get("/sessao")).json()["empresa"]["id"], str(A))

    async def test_refused_password_answers_the_same_for_every_account(self):
        self.query("UPDATE users SET deactivated_at = now() WHERE id = %s", BRUNO)
        browser = self.tab()
        for email in (self.email(ANA), self.email(BRUNO), "elisa@demo.example", "ninguem@demo.example"):
            bodies = [
                self.refused(await browser.post("/sessao", email=email, senha=WRONG), 401, "senha_recusada")
                for _ in range(3)
            ]
            phrase = {"detail": "E-mail ou senha incorretos.", "motivo": "senha_recusada"}
            self.assertEqual(bodies, [phrase, phrase, phrase | {"espera": 15}])
            answer = await browser.post("/sessao", email=email, senha=PASSWORD)
            waiting = self.refused(answer, 429, "aguardar")
            self.assertEqual(answer.headers["retry-after"], str(waiting["espera"]))
        self.assertEqual(self.value("SELECT count(*) FROM sessions"), 0)

    async def test_malformed_requests(self):
        browser = self.tab()
        self.refused(await browser.post("/sessao", email="sem arroba", senha="x"), 422, "senha_recusada")
        for body in ({}, {"email": "ana@demo.example"}, {"email": "ana@demo.example", "senha": ""}):
            self.assertEqual((await browser.post("/sessao", **body)).status_code, 422)
        self.assertEqual(self.value("SELECT count(*) FROM password_attempts"), 0)

    async def test_busy_server_asks_to_wait_without_counting(self):
        with patch.object(passwords, "_in_use", passwords.MAX_SIMULTANEOUS + passwords.MAX_WAITING):
            answer = await self.tab().post("/sessao", email=self.email(ANA), senha=PASSWORD)
        self.refused(answer, 503, "ocupado")
        self.assertEqual(answer.headers["retry-after"], "5")
        self.assertEqual(self.value("SELECT count(*) FROM password_attempts"), 0)

    async def test_code_planted_in_the_browser_never_becomes_a_session(self):
        planted = "a" * 43
        browser = self.tab(planted)
        await browser.post("/sessao", email=self.email(ANA), senha=PASSWORD)
        self.assertNotEqual(browser.code, planted)
        self.refused(await self.tab(planted).get("/sessao"), 401, "sem_sessao")

    async def test_entering_again_replaces_only_the_session_of_this_browser(self):
        here, elsewhere = await self.signed_in(ANA), await self.signed_in(ANA)
        old = here.code
        await here.post("/sessao", email=self.email(FABIO), senha=PASSWORD)
        self.refused(await self.tab(old).get("/sessao"), 401, "sessao_encerrada")
        self.assertEqual((await here.get("/sessao")).json()["email"], self.email(FABIO))
        self.assertEqual((await elsewhere.get("/sessao")).status_code, 200)

    async def test_codes_and_passwords_never_reach_the_logs(self):
        with self.assertLogs(level="DEBUG") as logs:
            browser = await self.signed_in(FABIO, A)
            await browser.post("/sessao/confirmacao", senha=WRONG)
            await browser.post("/sessao/saida")
        for secret in (browser.code or "sem-codigo", PASSWORD, WRONG, self.email(FABIO)):
            self.assertNotIn(secret, "\n".join(logs.output))


class ConfirmingTests(SessionRouteTestCase):
    async def test_promotion_asks_for_the_password_again(self):
        browser = await self.signed_in(FABIO, B)
        self.query("UPDATE company_memberships SET role = 'admin' WHERE user_id = %s AND company_id = %s", FABIO, A)
        body = self.refused(await browser.post("/sessao/empresa", empresa=str(A)), 403, "confirmar_senha")
        self.assertIn("Confirme sua senha", body["detail"])
        self.assertEqual((await browser.get("/sessao")).json()["empresa"]["id"], str(B))  # continua onde estava
        wrong = self.refused(
            await browser.post("/sessao/confirmacao", senha=WRONG, empresa=str(A)), 403, "senha_recusada"
        )
        self.assertEqual(wrong["detail"], "Senha incorreta.")
        before = browser.code
        answer = await browser.post("/sessao/confirmacao", senha=PASSWORD, empresa=str(A))
        self.assertEqual((answer.json(), browser.code == before), ({"etapa": "pronta"}, False))
        self.assertEqual((await browser.get("/sessao")).json()["empresa"]["perfil"], "admin")

    async def test_without_a_company_the_person_stays_where_they_were(self):
        browser = await self.signed_in(FABIO, B)
        await browser.post("/sessao/confirmacao", senha=PASSWORD)
        self.assertEqual((await browser.get("/sessao")).json()["empresa"]["id"], str(B))

    async def test_wrong_password_does_not_extend_the_session(self):
        browser = await self.signed_in(ANA)
        self.age(browser.code, idle=20)
        used = self.row(browser.code, "last_activity_at")
        await browser.post("/sessao/confirmacao", senha=WRONG)
        await browser.get("/sessao")  # a página pergunta sozinha
        self.assertEqual(self.row(browser.code, "last_activity_at"), used)


class LeavingTests(SessionRouteTestCase):
    async def test_leaving_ends_only_this_session_and_can_be_repeated(self):
        here, elsewhere = await self.signed_in(ANA), await self.signed_in(ANA)
        code = here.code
        answer = await here.post("/sessao/saida")
        self.assertEqual((answer.json(), here.code), ({"resultado": "encerrada"}, ""))
        self.assertIn("Max-Age=0", answer.headers["set-cookie"])
        self.assertEqual((await self.tab(code).post("/sessao/saida")).json(), {"resultado": "ja_encerrada"})
        self.assertEqual((await here.post("/sessao/saida")).json(), {"resultado": "nenhuma"})
        self.assertEqual((await elsewhere.get("/sessao")).status_code, 200)
        for path in ("/sessao", ORDERS, "/auth/bling/status"):
            self.refused(await self.tab(code).get(path), 401, "sessao_encerrada")

    async def test_code_replaced_in_another_tab_still_leaves(self):
        """O defeito que motivou a classe própria: a conferência recusaria este código antes da saída."""
        first = await self.signed_in(FABIO, A)
        second = self.tab(first.code)
        await second.post("/sessao/empresa", empresa=str(B))
        self.assertEqual((await first.post("/sessao/saida")).json(), {"resultado": "encerrada"})
        self.refused(await second.get("/sessao"), 401, "sessao_encerrada")

    async def test_leaving_everywhere_needs_the_current_code(self):
        first, elsewhere = await self.signed_in(FABIO, A), await self.signed_in(FABIO)
        second = self.tab(first.code)
        await second.post("/sessao/empresa", empresa=str(B))
        body = self.refused(await first.post("/sessao/saida-geral"), 409, "sessao_mudou")
        self.assertIn("nada foi encerrado", body["detail"])
        self.assertEqual((await elsewhere.get("/sessao")).status_code, 200)
        answer = await second.post("/sessao/saida-geral")
        self.assertEqual((answer.json(), second.code), ({"encerradas": 2}, ""))
        self.refused(await elsewhere.get("/sessao"), 401, "sessao_encerrada")
        self.refused(await elsewhere.post("/sessao/saida-geral"), 401, "sessao_encerrada")

    async def test_expired_session_is_not_a_success(self):
        browser, other = await self.signed_in(ANA), await self.signed_in(ANA)
        self.age(browser.code, idle=31)
        self.refused(await self.tab(browser.code).post("/sessao/saida-geral"), 401, "sessao_vencida")
        self.assertEqual((await browser.post("/sessao/saida")).json(), {"resultado": "vencida"})
        self.assertEqual((await other.get("/sessao")).status_code, 200)

    async def test_without_an_answer_from_the_database_the_cookie_stays(self):
        """Apagá-lo deixaria a sessão aberta sem ninguém mais poder encerrá-la daqui."""
        browser = await self.signed_in(ANA)
        code = browser.code
        for path, operation in (("/sessao/saida", "close_session"), ("/sessao/saida-geral", "close_all_sessions")):
            with patch(f"app.routers.sessions.{operation}", side_effect=DatabaseUnavailable()):
                answer = await browser.post(path)
            self.assertEqual((answer.status_code, browser.code), (503, code))
            self.assertNotIn("set-cookie", answer.headers)
        self.assertEqual((await browser.post("/sessao/saida")).json(), {"resultado": "encerrada"})

    async def test_other_sites_cannot_end_a_session(self):
        browser = await self.signed_in(ANA)
        for headers in (
            {"sec-fetch-site": "cross-site"},
            {"sec-fetch-site": "same-site"},
            {"origin": "http://bling-ai.localhost:9000"},
            {"origin": "https://bling-ai.localhost:8000"},
        ):
            for path in ("/sessao/saida", "/sessao/saida-geral", "/sessao/empresa"):
                self.assertEqual((await browser.send("POST", path, {}, **headers)).status_code, 403)
        answer = await self.http.post("/sessao/saida", headers={"cookie": f"{SESSION_COOKIE}={browser.code}"})
        self.assertEqual(answer.status_code, 403)  # sem dizer de onde vem
        self.assertEqual((await browser.get("/sessao")).status_code, 200)


class ProtectionTests(SessionRouteTestCase):
    async def test_who_reaches_the_orders_of_the_company(self):
        self.query("INSERT INTO company_memberships (company_id, user_id, role) VALUES (%s, %s, 'owner')", B, HUGO)
        self.backdate_links()
        cases = (
            (ANA, A, 409, None),  # passou pela proteção: falta conectar o Bling
            (HUGO, A, 409, None),  # administrador
            (BRUNO, A, 403, NO_UNITS_YET),
            (FABIO, A, 403, NO_UNITS_YET),
            (DAVI, B, 409, None),  # cada empresa conecta a sua
            (HUGO, B, 409, None),
        )
        for person, company, status_code, reason in cases:
            with self.subTest(person=person, company=company):
                browser = await self.signed_in(person, company)
                answer = await browser.get(ORDERS)
                self.assertEqual(answer.status_code, status_code, answer.text)
                view = (await browser.get("/sessao")).json()
                self.assertEqual((view["impedimento"], "pedidos" in view["pode"]), (reason, reason is None))
                self.assertIn("chat", view["pode"])
                if reason:
                    self.assertEqual(self.refused(answer, 403, "sem_permissao")["detail"], reason)

    async def test_losing_access_stops_the_next_request(self):
        member = "UPDATE company_memberships SET {} WHERE user_id = %s AND company_id = %s"
        # Um segundo proprietário, para o banco aceitar rebaixar ou desligar Ana.
        self.query("INSERT INTO company_memberships (company_id, user_id, role) VALUES (%s, %s, 'owner')", A, DAVI)
        for change, undo in (
            (member.format("role = 'manager'"), member.format("role = 'owner'")),
            (member.format("deactivated_at = now()"), member.format("deactivated_at = NULL")),
        ):
            browser = await self.signed_in(ANA)
            self.assertEqual((await browser.get(ORDERS)).status_code, 409)
            self.query(change, ANA, A)
            self.refused(await browser.get(ORDERS), 401, "sessao_encerrada")
            self.query(undo, ANA, A)
            self.refused(await browser.get(ORDERS), 401, "sessao_encerrada")  # recontratar não a devolve
            self.backdate_links()

    async def test_access_lost_while_waiting_for_the_model_or_for_the_orders(self):
        """Quem perde o acesso no meio não recebe o que já vinha, e o que ainda não foi pedido não é."""
        self.query("INSERT INTO company_memberships (company_id, user_id, role) VALUES (%s, %s, 'owner')", A, DAVI)
        role = "UPDATE company_memberships SET role = %s WHERE user_id = %s AND company_id = %s"
        page = SalesOrdersPage([{"id": 1, "numero": 4301, "data": "2026-12-01", "total": 10, "situacao": {}}], False)
        period = {"data_inicial": "2026-12-01", "data_final": "2026-12-02"}
        lose = False

        async def orders(reading, *_args, **_options):
            reading._generation = 0  # a consulta de verdade anota a conexão que usou; esta empresa ainda não tem uma
            if lose:
                self.query(role, "manager", ANA, A)
            return page

        async def model(*_):
            if lose:
                self.query(role, "manager", ANA, A)
            return ToolProposal(LIST_ORDERS, period)

        question = {"mensagem": "Pedidos entre 01/12/2026 e 02/12/2026"}
        approve(self, A, "openai-gpt-6-luna")
        with (
            patch("app.sales_service.list_sales_orders", side_effect=orders) as asked,
            patch("app.routers.chat.propose_query", side_effect=model),
            patch("app.routers.chat.configured", return_value=Configured(None, CATALOG["openai-gpt-6-luna"])),
        ):
            for call, expected in (
                (lambda browser: browser.get(ORDERS), 1),
                (lambda browser: browser.post("/chat", **question), 0),
            ):
                browser, lose = await self.signed_in(ANA), False
                self.assertIn("4301", (await call(browser)).text)  # com o acesso, a mesma consulta responde
                asked.reset_mock()
                lose = True
                answer = await call(browser)
                self.refused(answer, 401, "sessao_encerrada")
                self.assertNotIn("4301", answer.text)
                self.assertEqual(asked.call_count, expected)
                self.query(role, "owner", ANA, A)
                self.backdate_links()

    async def test_deadlines_are_seen_by_the_routes(self):
        for change in ({"idle": 31}, {"total": 721}):
            browser = await self.signed_in(ANA)
            self.age(browser.code, **change)
            self.refused(await browser.get(ORDERS), 401, "sessao_vencida")
            self.refused(await browser.get("/sessao"), 401, "sessao_vencida")

    async def test_only_what_the_person_does_counts_as_activity(self):
        browser = await self.signed_in(ANA)
        self.age(browser.code, idle=20)
        used = self.row(browser.code, "last_activity_at")
        for path in ("/sessao", "/auth/bling/status", "/pedidos/vendas/situacoes", "/health"):
            await browser.get(path)
            self.assertEqual(self.row(browser.code, "last_activity_at"), used, path)
        await browser.get(ORDERS)
        self.assertGreater(self.row(browser.code, "last_activity_at"), used)

    async def test_blocked_between_the_check_and_the_profile(self):
        browser, real = await self.signed_in(HUGO), app.state.guard

        async def block_after(request):
            await real(request)
            self.query("UPDATE users SET deactivated_at = now() WHERE id = %s", HUGO)

        with patch.object(app.state, "guard", block_after):
            self.refused(await browser.get("/sessao"), 401, "sessao_encerrada")

    async def test_dismissed_between_the_check_and_the_profile(self):
        """Sem isto, a resposta diria "pronta" sem empresa nenhuma, e a página não saberia o que mostrar."""
        self.query("INSERT INTO company_memberships (company_id, user_id, role) VALUES (%s, %s, 'owner')", A, DAVI)
        browser, real = await self.signed_in(ANA), app.state.guard

        async def dismiss_after(request):
            await real(request)
            self.query("UPDATE company_memberships SET deactivated_at = now() WHERE user_id = %s", ANA)

        with patch.object(app.state, "guard", dismiss_after):
            self.refused(await browser.get("/sessao"), 401, "sessao_encerrada")

    async def test_company_out_of_reach_disappears_from_the_choice(self):
        for change in (
            f"UPDATE company_memberships SET deactivated_at = %s WHERE company_id = '{B}' AND user_id = '{FABIO}'",  # noqa: S608
            f"UPDATE companies SET deactivated_at = %s WHERE id = '{B}'",  # noqa: S608
        ):
            with self.subTest(change=change):
                browser = await self.signed_in(FABIO, A)
                self.assertEqual(len((await browser.get("/sessao")).json()["empresas"]), 2)
                self.query(change, "now")
                self.assertEqual([c["id"] for c in (await browser.get("/sessao")).json()["empresas"]], [str(A)])
                self.query(change, None)
                self.backdate_links()


class ConnectionOwnerTests(SessionRouteTestCase):
    """A conexão com o Bling pertence à sessão que a começou, conferida no banco de verdade."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.fake = FakeBling()
        self.connections.transport = self.fake.transport()
        faster = patch.object(bling_mcp, "FOLLOW_SECONDS", 0.05)
        faster.start()
        self.addCleanup(faster.stop)

    def task(self, company=A) -> asyncio.Task:
        return self.connections._local[company].task

    async def address(self, browser: Browser) -> str:
        """Como a página: pergunta pela situação até o endereço aparecer."""
        for _ in range(200):
            if url := (await browser.get("/auth/bling/status")).json()["authorization_url"]:
                return url
            await asyncio.sleep(0.02)
        self.fail("O endereço não apareceu.")

    async def answer(self, url: str) -> httpx.Response:
        query = parse_qs(urlparse(url).query)
        self.fake.code_challenge = query["code_challenge"][0]
        params = {"code": CODE, "state": query["state"][0], "iss": ISSUER}
        return await self.http.get(f"{CALLBACK_BASE}/auth/bling/callback", params=params)

    async def connect(self, browser: Browser) -> None:
        self.assertEqual((await browser.post("/auth/bling/connect")).status_code, 202)
        await self.answer(await self.address(browser))
        await self.task()
        self.assertEqual((await browser.get("/auth/bling/status")).json()["status"], "succeeded")

    async def test_answer_after_leaving_is_useless(self):
        browser = await self.signed_in(ANA)
        await self.connect(browser)

        async def leave_while_listing(_):
            await browser.post("/sessao/saida")
            return []

        with (
            patch.object(bling_mcp, "list_tools", leave_while_listing),
            self.assertLogs("uvicorn.error", "ERROR") as logs,
        ):
            await browser.post("/auth/bling/connect")
            await self.task()
        self.assertIn("Quem começou a conexão saiu", "".join(logs.output))
        again = await self.signed_in(ANA)
        self.assertEqual((await again.get("/auth/bling/status")).json()["status"], "failed")

    async def test_who_comes_back_can_connect_again_at_once(self):
        browser = await self.signed_in(ANA)
        await browser.post("/auth/bling/connect")
        url = await self.address(browser)
        body = (await browser.get("/auth/bling/status")).json()
        self.assertEqual((body["status"], body["authorization_url"]), ("running", url))
        other = await self.signed_in(HUGO)  # administra a mesma empresa, mas não começou
        body = (await other.get("/auth/bling/status")).json()
        self.assertEqual((body["status"], body["authorization_url"]), ("running", None))
        await browser.post("/sessao/saida")
        again = await self.signed_in(ANA)
        self.assertEqual((await again.get("/auth/bling/status")).json()["status"], "failed")
        self.assertEqual((await again.post("/auth/bling/connect")).status_code, 202)
        self.assertEqual((await other.post("/auth/bling/cancel")).status_code, 204)

    async def test_owner_of_another_company_starts_their_own(self):
        """Sem conexão anterior e sem alcançar a de A."""
        await self.connect(await self.signed_in(ANA))
        davi = await self.signed_in(DAVI, B)
        body = (await davi.get("/auth/bling/status")).json()
        self.assertEqual((body["status"], body["tools"]), ("idle", []))
        self.assertEqual((await davi.get(ORDERS)).status_code, 409)
        self.assertEqual((await davi.post("/auth/bling/connect")).status_code, 202)
        await self.answer(await self.address(davi))
        await self.task(B)
        self.assertEqual((await davi.get("/auth/bling/status")).json()["status"], "succeeded")

    async def test_an_administrator_connects_until_the_profile_changes(self):
        """O perfil muda em dois momentos: antes de trocar o código e enquanto o acesso chega."""
        browser = await self.signed_in(HUGO)
        await self.connect(browser)

        async def demote(_):
            self.query("UPDATE company_memberships SET role = 'seller' WHERE user_id = %s", HUGO)
            return []

        with patch.object(bling_mcp, "list_tools", demote), self.assertLogs("uvicorn.error", "ERROR") as logs:
            await browser.post("/auth/bling/connect")
            await self.task()
        self.assertIn("Quem começou a conexão saiu", "".join(logs.output))
        self.backdate_links()
        again = await self.signed_in(HUGO)
        for path in ("status", "tools"):  # quem perdeu o perfil também deixa de ver os dados técnicos
            self.refused(await again.get(f"/auth/bling/{path}"), 403, "sem_permissao")

    async def test_answer_after_losing_the_session_is_not_exchanged(self):
        """O Bling simulado autoriza, mas a sessão mudou enquanto a pessoa estava na página dele."""
        self.query("INSERT INTO company_memberships (company_id, user_id, role) VALUES (%s, %s, 'owner')", A, DAVI)
        self.query("INSERT INTO company_memberships (company_id, user_id, role) VALUES (%s, %s, 'seller')", B, ANA)
        self.backdate_links()
        member = "UPDATE company_memberships SET {} WHERE user_id = %s AND company_id = %s"
        cases = {
            "saiu": lambda browser: browser.post("/sessao/saida"),
            "saiu de todas": lambda browser: browser.post("/sessao/saida-geral"),
            "entrou outra pessoa": lambda browser: browser.post("/sessao", email=self.email(HUGO), senha=PASSWORD),
            "trocou de empresa": lambda browser: browser.post("/sessao/empresa", empresa=str(B)),
            "parou": lambda browser: self.age(browser.code, idle=31),
            "venceu": lambda browser: self.age(browser.code, total=721),
            "virou gerente": lambda _: self.query(member.format("role = 'manager'"), ANA, A),
            "foi desligada": lambda _: self.query(member.format("deactivated_at = now()"), ANA, A),
            "foi bloqueada": lambda _: self.query("UPDATE users SET deactivated_at = now() WHERE id = %s", ANA),
        }
        for name, change in cases.items():
            with self.subTest(change=name):
                browser = await self.signed_in(ANA, A)
                self.assertEqual((await browser.post("/auth/bling/connect")).status_code, 202)
                url = await self.address(browser)
                if inspect.isawaitable(pending := change(browser)):
                    await pending
                answer = await self.answer(url)
                self.assertEqual((answer.status_code, answer.headers["location"]), (303, f"{BASE}/"))
                with self.assertLogs("uvicorn.error", "ERROR") as logs:
                    await asyncio.wait_for(self.task(), 10)
                self.assertIn("Quem começou a conexão saiu", "".join(logs.output))
                self.assertEqual(
                    (self.fake.token_requests, self.value("SELECT count(*) FROM bling_connections")), ([], 0)
                )
            self.query(member.format("role = 'owner', deactivated_at = NULL"), ANA, A)
            self.query("UPDATE users SET deactivated_at = NULL WHERE id = %s", ANA)
            self.backdate_links()

    async def test_others_cannot_start_or_follow_it(self):
        for person, company in ((BRUNO, A), (FABIO, A)):
            browser = await self.signed_in(person, company)
            for method, path in (("POST", "connect"), ("POST", "cancel"), ("GET", "status"), ("GET", "tools")):
                self.refused(await browser.send(method, f"/auth/bling/{path}"), 403, "sem_permissao")
        self.assertEqual(self.value("SELECT count(*) FROM bling_attempts"), 0)


class EmailRouteTests(SessionRouteTestCase):
    """Da senha certa ao e-mail comprovado, pelo cookie e pelas rotas."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.query("UPDATE users SET email_verified_at = NULL")

    async def link(self) -> str:
        message = "SELECT id FROM outgoing_emails WHERE closed_at IS NULL AND kind = 'verify'"
        return await code_for(self.worker, self.value(message))

    async def test_nothing_about_the_companies_appears_before_the_proof(self):
        browser = self.tab()
        entered = await browser.post("/sessao", email=self.email(FABIO), senha=PASSWORD)
        self.assertEqual(entered.json(), {"etapa": "email"})
        view = (await browser.get("/sessao")).json()
        self.assertEqual({key for key, value in view.items() if value}, {"etapa", "email", "expira_em", "contexto"})
        for path, body in (("/sessao/empresa", {"empresa": str(A)}), ("/sessao/confirmacao", {"senha": PASSWORD})):
            self.refused(await browser.post(path, **body), 403, "confirmar_email")
        self.refused(await browser.get(ORDERS), 403, "confirmar_email")
        self.refused(await browser.post("/sessao/saida-geral"), 403, "confirmar_email")

    async def test_link_opened_in_another_browser(self):
        here, there = await self.signed_in(FABIO), self.tab()
        asked = await here.post("/sessao/email/envio")
        self.assertEqual((asked.status_code, asked.json()), (202, {"resultado": "pedido"}))
        self.assertEqual((await here.get("/sessao")).json()["envio"], "waiting")
        wait = self.refused(await here.post("/sessao/email/envio"), 429, "aguardar")["espera"]
        self.assertTrue(0 < wait <= 60)
        code = await self.link()
        # Abrir a página do link não confirma, e sem entrar ele não vale nada.
        self.assertEqual((await there.get("/confirmar-email")).status_code, 200)
        self.refused(await there.post("/sessao/email/confirmacao", codigo=code), 401, "sem_sessao")
        await there.post("/sessao", email=self.email(BRUNO), senha=PASSWORD)
        with self.assertLogs("app.access", "WARNING"):
            self.refused(await there.post("/sessao/email/confirmacao", codigo=code), 403, "link_recusado")

        await there.post("/sessao", email=self.email(FABIO), senha=PASSWORD)
        before = there.code
        done = await there.post("/sessao/email/confirmacao", codigo=code)
        self.assertEqual((done.status_code, done.json()), (200, {"etapa": "empresa"}))
        self.assertNotEqual(there.code, before)
        self.assertNotIn(code, done.text)
        self.assertEqual(len((await there.get("/sessao")).json()["empresas"]), 2)
        # A outra aba, na própria sessão, também passou da etapa.
        self.assertEqual((await here.get("/sessao")).json()["etapa"], "empresa")
        self.refused(await here.post("/sessao/email/confirmacao", codigo=code), 403, "escolher_empresa")
        await here.post("/sessao/empresa", empresa=str(A))
        self.refused(await here.post("/sessao/email/envio"), 409, "etapa_concluida")

    async def test_expired_link_and_daily_limit(self):
        browser = await self.signed_in(ANA)
        await browser.post("/sessao/email/envio")
        code = await self.link()
        old = "created_at = now() - interval '2 days', expires_at = now() - interval '1 second'"
        self.query(f"UPDATE outgoing_emails SET {old}")  # noqa: S608
        with self.assertLogs("app.access", "WARNING"):
            self.refused(await browser.post("/sessao/email/confirmacao", codigo=code), 410, "link_recusado")
        self.query(
            "INSERT INTO outgoing_emails (kind, user_id, email, created_at, expires_at, closed_at, close_reason) "
            "SELECT 'verify', %s, %s, now() - interval '1 hour', now() + interval '1 day', now(), 'cancelled' "
            "FROM generate_series(1, 10)",
            ANA,
            self.email(ANA),
        )
        self.assertIn("amanhã", self.refused(await browser.post("/sessao/email/envio"), 429, "aguardar")["detail"])


class StepTests(unittest.TestCase):
    def test_every_living_step_has_a_screen_or_a_refusal(self):
        from app.routers.sessions import _step_name

        screens = {
            Step.EMAIL: "email",
            Step.SECOND_FACTOR: "segundo_fator",
            Step.ENROLLMENT: "cadastro_fator",
            Step.COMPANY: "empresa",
            Step.READY: "pronta",
        }
        self.assertEqual({step: _step_name(step) for step in screens}, screens)
        for step in set(Step) - screens.keys():
            with self.assertRaises(Exception) as caught:
                _step_name(step)
            self.assertIn(caught.exception.status_code, (401, 403))


if __name__ == "__main__":
    unittest.main()
