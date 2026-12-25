"""Uma aba parada em uma empresa não age em outra, e voltar à empresa não devolve o que a troca encerrou.

O cookie é do navegador inteiro; o que uma aba mostra, só dela. Cada `Page` guarda o contexto que recebeu ao abrir, como
a página faz, e o apresenta em cada pedido. Desenho em docs/SESSIONS.md.
"""

import asyncio
import unittest
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial

from access_support import identity
from app_support import BASE
from assistant_support import AssistantTestCase, Reading
from session_support import ANA, FABIO, SETTINGS, A, B, approve
from test_bling_storage import StorageTestCase, access

from app.access.context import ContextOver, SessionMark, company_transaction
from app.access.permissions import AccessDenied, Permission
from app.assistant import conversations as store
from app.assistant import memory
from app.assistant.catalog import CATALOG
from app.assistant.contracts import Usage
from app.assistant.conversations import Kind, State, Whole
from app.assistant.ledger import Feature, spending
from app.assistant.streaming import Kept, Piece
from app.http_security import CONTEXT_HEADER, SESSION_COOKIE
from app.integrations.contracts import StarterLost
from app.routers.guard import still_allowed


class Page:
    """Uma aba do mesmo navegador: `jar` é o cookie de todas."""

    def __init__(self, http, jar: dict[str, str]) -> None:
        self.http, self.jar, self.context = http, jar, ""

    async def look(self) -> dict:
        view = (await self.send("GET", "/sessao")).json()
        self.context = view.get("contexto") or ""
        return view

    async def send(self, method: str, path: str, body: dict | None = None):
        headers = {"origin": BASE, "sec-fetch-site": "same-origin", "cookie": f"{SESSION_COOKIE}={self.jar['code']}"}
        if self.context:
            headers[CONTEXT_HEADER] = self.context
        answer = await self.http.request(method, path, json=body, headers=headers)
        if code := answer.cookies.get(SESSION_COOKIE):
            self.jar["code"] = code
        self.http.cookies.clear()
        return answer

    async def post(self, path: str, **body):
        return await self.send("POST", path, body)

    async def move(self, company: uuid.UUID) -> None:
        """Como a página faz: troca, e só depois pergunta onde está."""
        answer = await self.post("/sessao/empresa", empresa=str(company))
        if answer.status_code != 200:
            raise AssertionError(answer.text)
        await self.look()


class ContextTestCase(AssistantTestCase):
    """Fábio é proprietário das duas empresas, para nenhuma recusa vir do perfil."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.query("UPDATE company_memberships SET role = 'owner' WHERE user_id = %s", FABIO)
        self.backdate_links()
        self.jar = {"code": await self.enter(FABIO, A)}
        self.old, self.other = self.page(), self.page()
        await self.old.look()
        await self.other.look()

    def page(self) -> Page:
        return Page(self.http, self.jar)

    def stale(self, answer) -> None:
        self.assertEqual(answer.status_code, 409, answer.text)
        self.assertEqual(answer.json()["motivo"], "contexto_mudou")

    async def there_and_back(self) -> None:
        await self.other.move(B)
        await self.other.move(A)


class TabsTests(ContextTestCase):
    async def test_an_old_page_does_not_write_in_the_new_company(self):
        for company in (A, B):
            await memory.switch(self.database, identity(FABIO, company), True)
        await self.other.move(B)
        self.stale(await self.old.post("/memoria/itens", texto="A loja Aurora fecha mais cedo"))
        self.assertEqual(self.value("SELECT count(*) FROM chat_memories"), 0)
        self.stale(await self.old.post("/conversas", chave=str(uuid.uuid4())))
        self.assertEqual(self.value("SELECT count(*) FROM conversations"), 0)
        self.stale(await self.old.post("/painel/alertas/ligacao", ligados=True))

    async def test_the_history_of_a_temporary_chat_does_not_cross(self):
        """O histórico só existe na página: sem esta conferência, ele iria inteiro para a outra empresa."""
        await self.other.move(B)
        before = [{"pergunta": "Quanto vendeu a Aurora?", "tipo": "geral", "resposta": "Assunto da Aurora."}]
        self.stale(await self.old.post("/conversa-temporaria", mensagem="E agora?", anteriores=before))
        self.assertEqual((self.assistant.calls, self.value("SELECT count(*) FROM chat_temporary_runs")), (0, 0))

    async def test_an_old_page_does_not_read_the_new_company(self):
        await self.other.move(B)
        for path in ("/conversas", "/memoria", "/painel/alertas", "/equipe/unidades", "/integracoes"):
            with self.subTest(path=path):
                self.stale(await self.old.send("GET", path))

    async def test_returning_to_the_company_does_not_revive_the_old_page(self):
        await self.there_and_back()
        self.stale(await self.old.post("/conversas", chave=str(uuid.uuid4())))
        await self.old.look()  # perguntar de novo é o que a página faz com esta recusa
        self.assertEqual((await self.old.post("/conversas", chave=str(uuid.uuid4()))).status_code, 200)

    async def test_another_entrance_is_another_context(self):
        await self.old.post("/sessao/saida")
        self.jar["code"] = await self.enter(FABIO, A)
        self.stale(await self.old.post("/conversas", chave=str(uuid.uuid4())))

    async def test_a_request_must_say_where_it_was_made(self):
        self.old.context = ""
        for method, path in (("GET", "/conversas"), ("POST", "/memoria/exclusao"), ("POST", "/sessao/empresa")):
            with self.subTest(path=path):
                self.stale(await self.old.send(method, path, {"empresa": str(B)} if method == "POST" else None))

    async def test_nothing_crosses_while_two_pages_write_and_change(self):
        """A troca disputa com a gravação a cada volta. O que diz ser de uma empresa só pode estar nela."""
        for company in (A, B):
            await memory.switch(self.database, identity(FABIO, company), True)
        names, results = {A: "Aurora", B: "Reparo"}, []
        for turn in range(12):
            here, there = (A, B) if turn % 2 == 0 else (B, A)
            await self.old.look()
            answers = await asyncio.gather(
                *(self.old.post("/memoria/itens", texto=f"{names[here]} volta {turn} item {n}") for n in range(2)),
                self.other.move(there),
            )
            results += [answer.status_code for answer in answers[:2]]
        self.assertLessEqual(set(results), {201, 401, 409}, results)
        for company, name in names.items():
            wrong = "SELECT count(*) FROM chat_memories WHERE company_id = %s AND body NOT LIKE %s"
            self.assertEqual(self.value(wrong, company, f"{name}%"), 0)


class ThereAndBackTests(ContextTestCase):
    """Empresa A, empresa B e A de novo: o que começou antes não recupera a autorização."""

    async def test_the_permission_of_a_long_query_does_not_come_back(self):
        current = await self.read(self.jar["code"])
        allowed = partial(still_allowed, self.database, SETTINGS, current, Permission.USE_CHAT)
        self.assertTrue(await allowed())
        await self.there_and_back()
        self.assertFalse(await allowed())

    async def test_an_operation_already_past_the_door_is_refused_by_its_own_transaction(self):
        await memory.switch(self.database, identity(FABIO, A), True)
        who = (await self.read(self.jar["code"])).identity()
        await self.there_and_back()
        with self.assertRaises(AccessDenied):
            await memory.add(self.database, who, "Prefiro respostas curtas")
        with self.assertRaises(AccessDenied):
            async with company_transaction(self.database, who):
                self.fail("A transação de um contexto encerrado não pode começar.")
        self.assertEqual(self.value("SELECT count(*) FROM chat_memories"), 0)

    async def test_an_answer_that_was_being_written_is_not_delivered(self):
        place = (await self.old.post("/conversas", chave=str(uuid.uuid4()))).json()["id"]
        self.assistant.script = [Piece("Um "), self.there_and_back, Whole(Kind.GENERAL, "Um segredo da Aurora")]
        body = {"chave": str(uuid.uuid4()), "mensagem": "Oi"}
        reading = Reading(self.jar["code"], f"/conversas/{place}/perguntas", body, self.old.context)
        events = await reading.rest()
        self.assertEqual((events[-1][0], events[-1][1]["situacao"]["estado"]), ("fim", "interrompida"), events)
        self.assertEqual(self.query("SELECT body FROM chat_answers WHERE body IS NOT NULL"), [])

    async def test_the_place_and_the_cost_are_settled_even_after_the_change(self):
        """Encerrar o que já foi feito não é usar a empresa: a vaga é devolvida, e o gasto, registrado."""
        who = (await self.read(self.jar["code"])).identity()
        place = await store.create(self.database, who, uuid.uuid4())
        begun = await store.ask(self.database, who, place, uuid.uuid4(), "Oi")
        await self.there_and_back()
        self.assertTrue(await Kept(self.database, who, begun).close(State.INTERRUPTED))
        self.assertEqual(self.value("SELECT state FROM chat_answers"), "interrupted")
        approve(self, A)
        who = (await self.read(self.jar["code"])).identity()
        async with spending(self.database, who, Feature.QUESTION, uuid.uuid4(), CATALOG["simulado"], 1000, 30) as spent:
            await self.there_and_back()
            spent.usage = Usage(1, 0, 0)
        self.assertEqual(self.value("SELECT state FROM ai_usage"), "settled")


class CounterTests(ContextTestCase):
    """O número que distingue uma passagem da outra é do banco, e de mais ninguém."""

    async def test_only_the_change_of_company_moves_it_and_never_back(self):
        session = (await self.read(self.jar["code"])).session_id
        epoch = lambda: self.value("SELECT epoch FROM sessions WHERE id = %s", session)  # noqa: E731
        began = epoch()
        self.query("UPDATE sessions SET last_activity_at = last_activity_at, epoch = 99 WHERE id = %s", session)
        self.assertEqual(epoch(), began)
        self.query("UPDATE sessions SET company_id = %s, epoch = 1 WHERE id = %s", B, session)
        self.query("UPDATE sessions SET company_id = %s, epoch = 1 WHERE id = %s", A, session)
        self.assertEqual(epoch(), began + 2)

    async def test_the_answer_is_no_for_another_person_company_or_an_ended_session(self):
        current = await self.read(self.jar["code"])
        who = current.identity()
        strangers = (
            replace(who, user_id=ANA),
            replace(who, company_id=B),
            replace(who, mark=SessionMark(uuid.uuid4(), 1)),
        )
        for other in strangers:
            with self.assertRaises(ContextOver):
                async with company_transaction(self.database, other):
                    self.fail("O contexto não é desta pessoa nesta empresa.")
        async with company_transaction(self.database, who):
            pass
        await self.old.post("/sessao/saida")
        with self.assertRaises(ContextOver):
            async with company_transaction(self.database, who):
                self.fail("A sessão já tinha sido encerrada.")
        async with company_transaction(self.database, who.settling()):
            pass  # o que já foi gasto ainda pode ser acertado


class ConnectionTests(StorageTestCase):
    async def test_a_connection_with_the_erp_does_not_survive_the_change(self):
        self.query("UPDATE company_memberships SET role = 'owner' WHERE user_id = %s", FABIO)
        self.backdate_links()
        code = await self.enter(FABIO, A)
        current, attempt = await self.read(code), uuid.uuid4()
        who = identity(FABIO, A)
        self.assertTrue(await self.begin_as(current, who, attempt))
        for company in (B, A):
            code = (await self.choose(code, company)).token
        self.assertFalse((await self.store.attempt(who, current.session_id)).running)
        with self.assertRaises(StarterLost):
            await self.store.save(who, attempt, access(expires_at=datetime.now(UTC) + timedelta(hours=1)))
        self.assertEqual(self.value("SELECT count(*) FROM bling_connections"), 0)

    async def begin_as(self, current, who, attempt) -> bool:
        return await self.store.begin(who, current.identity().mark, attempt)


if __name__ == "__main__":
    unittest.main()
