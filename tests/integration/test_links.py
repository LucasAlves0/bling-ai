"""Vínculos com o Bling, computadores autorizados e o destino de um aviso, com PostgreSQL real.

Pessoas, lojas e códigos fictícios. A mesma loja "101" existe nas duas empresas, de propósito.
"""

import asyncio
import contextlib
import unittest
import uuid
from unittest.mock import patch

from access_support import AURORA, BRUNO, CARLA, DAVI, ELISA, HUGO, REPARO, identity, unit
from session_support import ANA, FABIO, SETTINGS, A, B, SessionTestCase, context_of
from sqlalchemy import text
from test_session_routes import SessionRouteTestCase

from app.access import computers, links, team, units
from app.access.computers import Situation
from app.access.links import PersonKind, PlaceKind
from app.access.permissions import AccessDenied, Role
from app.access.sessions import SessionIncomplete
from app.access.team import Desired, TeamChanged, TeamRefused
from app.access.tokens import hash_token
from app.config import WorkerDatabase
from app.database.errors import DatabaseFailure
from app.http_security import COMPUTER_COOKIE, CONTEXT_HEADER
from app.integrations import codes
from app.integrations.codes import Connector
from app.integrations.destination import Destination, Refusal, resolve_destination

NORTE, DEPOSITO, SUL = unit(AURORA, "Norte"), unit(AURORA, "Depósito"), unit(REPARO, "Sul")
SELLER, OPERATOR = PersonKind.SELLER, PersonKind.OPERATOR


class LinkTestCase(SessionTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.worker = self.open(WorkerDatabase)
        for company, owner in ((A, ANA), (B, DAVI)):
            self.query(
                "INSERT INTO bling_connections (company_id, connector, status, generation, scopes, token_endpoint, "
                "resource, connected_by, connected_at) VALUES (%s, 'bling_mcp', 'active', 1, '{bling:read}', 'x', 'x', "
                "%s, now())",
                company,
                owner,
            )

    def reconnect(self, account: str | None = None) -> None:
        self.query(
            "UPDATE bling_connections SET generation = generation + 1, account_id = %s WHERE company_id = %s",
            account,
            A,
        )

    async def store(
        self, external="101", place=DEPOSITO, actor=ANA, company=A, generation=1, kind=PlaceKind.STORE
    ) -> uuid.UUID:
        return await links.link_place(self.database, identity(actor, company), kind, generation, external, place)

    async def person(self, who=FABIO, external="7", kind=SELLER, actor=ANA, company=A, generation=1) -> uuid.UUID:
        return await links.link_person(self.database, identity(actor, company), generation, kind, external, who)

    async def read(self, actor=ANA, company=A) -> links.Links:
        return await links.list_links(self.database, identity(actor, company))

    async def refused(self, call, error=AccessDenied) -> None:
        with self.assertLogs("app.access", "WARNING"), self.assertRaises(error):
            await call

    def version(self, person) -> object:
        return self.value(
            "SELECT updated_at FROM company_memberships WHERE user_id = %s AND company_id = %s", person, A
        )

    async def computer(self, who=FABIO, place=DEPOSITO, company=A, actor=ANA) -> tuple[str, str, uuid.UUID]:
        """A sessão, o código do computador e o identificador, já autorizado."""
        session = await self.enter(who, company)
        token = await computers.request_computer(self.database, SETTINGS, session, "Caixa 1")
        found = await self.present(session, token)
        await computers.authorize_computer(self.database, identity(actor, company), found.id, place)
        return session, token, found.id

    async def present(self, session: str, token: str) -> computers.ThisComputer:
        return await computers.present_computer(self.database, SETTINGS, session, token)

    def trail_of(self, company=A) -> list[tuple[str, str]]:
        return self.query("SELECT action, outcome FROM audit_events WHERE company_id = %s ORDER BY id", company)


class LinkingTests(LinkTestCase):
    async def test_each_company_links_its_own_and_equal_codes_do_not_mix(self):
        await self.store()
        await self.store(place=SUL, actor=DAVI, company=B)
        await self.person()
        await self.person(ELISA, actor=DAVI, company=B)
        mine, theirs = await self.read(), await self.read(DAVI, B)
        self.assertEqual([(s.external_id, s.unit.name, s.holds) for s in mine.stores], [("101", "Depósito", True)])
        self.assertEqual([(s.external_id, s.unit.name) for s in theirs.stores], [("101", "Sul")])
        self.assertEqual([(p.external_id, p.person_id) for p in mine.people], [("7", FABIO)])
        self.assertEqual([(p.external_id, p.person_id) for p in theirs.people], [("7", ELISA)])
        self.assertEqual(
            self.trail_of(), [("store_link.confirmed", "succeeded"), ("person_link.confirmed", "succeeded")]
        )

    async def test_only_who_may_and_only_inside_the_company(self):
        await self.refused(self.store(actor=HUGO))  # administrador não define o que é uma unidade
        await self.refused(self.person(HUGO, actor=HUGO))  # nem mexe em quem tem o mesmo perfil
        await self.refused(self.person(ANA, actor=HUGO))
        for actor in (BRUNO, FABIO):
            await self.refused(self.store(actor=actor))
            await self.refused(self.person(actor=actor))
            with self.assertRaises(AccessDenied):
                await self.read(actor)
        await self.refused(self.store(place=SUL), TeamRefused)  # de outra empresa: como se não existisse
        await self.refused(self.store(place=uuid.uuid4()), TeamRefused)
        for person in (DAVI, CARLA, uuid.uuid4()):  # outra empresa, desligada e inexistente: a mesma resposta
            await self.refused(self.person(person))
        await self.person(actor=HUGO)
        self.assertEqual(len((await self.read(HUGO)).people), 1)
        self.assertFalse((await self.read(HUGO)).may_link_stores)
        other = await self.store(place=SUL, actor=DAVI, company=B)
        await self.refused(links.unlink_place(self.database, identity(ANA), PlaceKind.STORE, other))
        self.assertEqual(len((await self.read(DAVI, B)).stores), 1)

    async def test_two_confirmations_at_once_speak_of_the_same_link(self):
        """D6-04: as duas procuram antes de qualquer uma gravar, e a trilha não pode citar um vínculo que não existe."""
        looking, both = 0, asyncio.Event()
        real = links.administering

        @contextlib.asynccontextmanager
        async def together(*arguments, **options):
            nonlocal looking
            looking += 1
            if looking == 2:
                both.set()
            await both.wait()
            async with real(*arguments, **options) as operation:
                yield operation

        for confirm, table, action in (
            (self.store, "bling_store_links", "store_link.confirmed"),
            (self.person, "bling_person_links", "person_link.confirmed"),
        ):
            looking = 0
            both.clear()
            with self.subTest(table=table), patch.object(links, "administering", together):
                found = await asyncio.gather(confirm(), confirm())
                kept = self.query(f"SELECT id FROM {table}")  # noqa: S608 (lista fixa)
                self.assertEqual([(one,) for one in found], kept * 2)
                trail = "SELECT resource_id FROM audit_events WHERE action = %s AND outcome = 'succeeded'"
                self.assertEqual(self.query(trail, action), kept * 2)

    async def test_one_code_never_has_two_owners(self):
        await self.store()
        await self.refused(self.store(place=NORTE), TeamRefused)
        await self.person()
        await self.refused(self.person(BRUNO), TeamRefused)
        await self.person(BRUNO, kind=OPERATOR)  # o mesmo número, em outro cadastro do Bling
        await self.store("102")  # uma unidade pode reunir duas lojas
        both = [self.store("103", place) for place in (DEPOSITO, NORTE)]
        with self.assertLogs("app.access", "WARNING"):
            results = await asyncio.gather(*both, return_exceptions=True)
        self.assertEqual(sum(isinstance(result, TeamRefused) for result in results), 1)
        for external in ("", " ", "a b", "ç", "x" * 65, "1\n2"):
            with self.subTest(external=external), self.assertRaises(TeamRefused):
                await self.store(external)

    async def test_links_belong_to_the_connection_they_were_confirmed_in(self):
        store, person = await self.store(), await self.person()
        self.reconnect()
        found = await self.read()
        self.assertEqual((found.stores[0].holds, found.people[0].holds), (False, False))
        await self.refused(self.store(), TeamChanged)  # a tela ainda mostrava a conexão anterior
        self.assertEqual((await self.store(generation=2), await self.person(generation=2)), (store, person))
        found = await self.read()
        self.assertEqual((found.stores[0].holds, found.people[0].holds), (True, True))
        self.query("UPDATE bling_connections SET status = 'reconnect', ended_at = now() WHERE company_id = %s", A)
        self.assertFalse((await self.read()).stores[0].holds)
        await self.refused(self.store("102", generation=2), TeamChanged)

    async def test_a_proven_account_keeps_the_links_and_another_one_does_not(self):
        self.reconnect("conta-1")
        await self.store(generation=2)
        self.reconnect("conta-1")
        self.assertTrue((await self.read()).stores[0].holds)
        self.reconnect("conta-2")
        self.assertFalse((await self.read()).stores[0].holds)

    async def test_the_end_of_an_access_ends_what_depended_on_it(self):
        await self.store("105", NORTE)
        await self.person()
        session, token, _ = await self.computer()
        await team.dismiss(self.database, identity(ANA), FABIO, self.version(FABIO))
        found = await self.read()
        self.assertEqual((found.people, len(found.stores)), ([], 1))
        self.query(
            "UPDATE company_memberships SET deactivated_at = NULL WHERE user_id = %s AND company_id = %s", FABIO, A
        )
        self.assertEqual((await self.read()).people, [])  # voltar à empresa não traz o vínculo
        self.assertEqual(
            self.query("SELECT end_reason FROM computers UNION ALL SELECT end_reason FROM bling_person_links"),
            [("access_ended",)] * 2,
        )
        moment = self.value("SELECT updated_at FROM units WHERE id = %s", NORTE)
        with contextlib.suppress(TeamRefused):
            await units.deactivate_unit(self.database, identity(ANA), NORTE, moment)
        self.query("UPDATE units SET deactivated_at = now() WHERE id = %s", NORTE)
        self.assertEqual((await self.read()).stores, [])
        await self.store("105")  # o código fica livre para outra unidade

    async def test_the_database_alone_limits_units_and_writing(self):
        """DT-32: sem nenhum filtro no código, um gerente só lê o vínculo da unidade dele."""
        await self.store()
        await self.store("105", NORTE)
        await self.person()
        await self.person(BRUNO, "8")
        rows = {}
        for who, company in ((ANA, A), (HUGO, A), (BRUNO, A), (DAVI, B), (None, None)):
            async with self.raw(who, company) as session:
                stores = await session.scalars(text("SELECT external_id FROM bling_store_links ORDER BY 1"))
                people = await session.scalars(text("SELECT external_id FROM bling_person_links ORDER BY 1"))
                rows[who] = (list(stores), list(people))
        everything = (["101", "105"], ["7", "8"])
        self.assertEqual(
            rows, {ANA: everything, HUGO: everything, BRUNO: (["105"], ["8"]), DAVI: ([], []), None: ([], [])}
        )
        for statement in (
            "UPDATE bling_store_links SET unit_id = unit_id",
            "DELETE FROM bling_person_links",
            "INSERT INTO computers DEFAULT VALUES",
            "SELECT token_hash FROM computers",
            "SELECT * FROM resolve_bling_destination(NULL, NULL, NULL, NULL, NULL, NULL, 1, 1)",
        ):
            with self.subTest(statement=statement), self.assertRaises(DatabaseFailure):
                async with self.raw(ANA, A) as session:
                    await session.execute(text(statement))


class ComputerTests(LinkTestCase):
    async def test_from_the_request_to_the_removal(self):
        session = await self.enter(FABIO, A)
        token = await computers.request_computer(self.database, SETTINGS, session, " Caixa 1 ")
        mine = await self.present(session, token)
        self.assertEqual((mine.situation, mine.label, mine.unit), (Situation.PENDING, "Caixa 1", None))
        waiting = (await computers.list_computers(self.database, identity(ANA)))[0]
        self.assertEqual((waiting.check_code, waiting.person_id), (mine.check_code, FABIO))
        self.assertRegex(mine.check_code, r"^\d{6}$")
        await self.refused(computers.authorize_computer(self.database, identity(ANA), mine.id, SUL), TeamRefused)
        await computers.authorize_computer(self.database, identity(HUGO), mine.id, DEPOSITO)
        now = await self.present(session, token)
        self.assertEqual((now.situation, now.unit, now.check_code), (Situation.AUTHORIZED, "Depósito", None))
        await self.refused(computers.authorize_computer(self.database, identity(ANA), mine.id, DEPOSITO), TeamChanged)
        await computers.remove_computer(self.database, identity(ANA), mine.id)
        self.assertEqual((await self.present(session, token)).situation, Situation.UNKNOWN)
        self.assertEqual(await computers.list_computers(self.database, identity(ANA)), [])
        actions = [action for action, outcome in self.trail_of() if outcome == "succeeded"]
        self.assertEqual(actions, ["computer.authorized", "computer.removed"])

    async def test_it_is_worth_nothing_for_somebody_else(self):
        _, token, found = await self.computer()
        for who, company in ((BRUNO, A), (FABIO, B), (DAVI, B)):
            session = await self.enter(who, company)
            self.assertEqual(await self.present(session, token), computers.ThisComputer(Situation.UNKNOWN))
        for value in (None, "", "curto", "x" * 43):
            self.assertEqual((await self.present(session, value)).situation, Situation.UNKNOWN)
        await self.refused(computers.remove_computer(self.database, identity(DAVI, B), found))
        await self.refused(computers.remove_computer(self.database, identity(BRUNO), found))
        self.assertFalse(await computers.leave_computer(self.database, identity(BRUNO), found))
        self.assertTrue(await computers.leave_computer(self.database, identity(FABIO), found))

    async def test_who_administers_does_not_authorize_who_is_above(self):
        session = await self.enter(ANA)
        await computers.request_computer(self.database, SETTINGS, session, "Escritório")
        found = (await computers.list_computers(self.database, identity(HUGO)))[0]
        self.assertFalse(found.manageable)
        await self.refused(computers.authorize_computer(self.database, identity(HUGO), found.id, DEPOSITO))
        await self.refused(computers.authorize_computer(self.database, identity(BRUNO), found.id, DEPOSITO))

    async def test_requests_do_not_pile_up_nor_last(self):
        session = await self.enter(FABIO, A)
        ask = [computers.request_computer(self.database, SETTINGS, session, f"Caixa {n}") for n in range(4)]
        tokens = await asyncio.gather(*ask)
        self.assertEqual(self.value("SELECT count(*) FROM computers WHERE ended_at IS NULL"), 1)
        seen = [(await self.present(session, token)).situation for token in tokens]
        self.assertEqual(seen.count(Situation.PENDING), 1)
        found = self.value("SELECT id FROM computers WHERE ended_at IS NULL")
        self.query("UPDATE computers SET expires_at = now() WHERE id = %s", found)
        self.assertEqual(await computers.list_computers(self.database, identity(ANA)), [])
        await self.refused(computers.authorize_computer(self.database, identity(ANA), found, DEPOSITO), TeamChanged)
        await self.leave(session)
        with self.assertRaises(SessionIncomplete):
            await computers.request_computer(self.database, SETTINGS, session, "Caixa")
        with self.assertRaises(SessionIncomplete):
            await self.present(session, tokens[0])
        for label in ("", "  ", "x" * 41, "a\nb"):
            with self.assertRaises(TeamRefused):
                await computers.request_computer(self.database, SETTINGS, session, label)


class DestinationTests(LinkTestCase):
    async def where(self, store="101", seller="7", operator: str | None = None, company=A, generation=1):
        return await resolve_destination(
            self.worker,
            SETTINGS,
            company,
            Connector.BLING_MCP,
            generation,
            store=store,
            seller=seller,
            operator=operator,
        )

    async def test_an_old_event_is_never_read_with_the_new_connection(self):
        """D6-03: os mesmos códigos, confirmados de novo para outra pessoa em outra unidade."""
        await self.store()
        await self.person()
        await self.computer()
        before = await self.where()
        self.assertEqual((before.user_id, before.unit_id), (FABIO, DEPOSITO))
        self.reconnect()
        for link in ("bling_store_links", "bling_person_links"):
            self.query(f"UPDATE {link} SET ended_at = now(), end_reason = 'removed'")  # noqa: S608 (lista fixa)
        await self.store(place=NORTE, generation=2)
        await self.person(BRUNO, generation=2)
        _, _, computer = await self.computer(BRUNO, NORTE)
        self.assertIs(await self.where(generation=1), Refusal.OLD_CONNECTION)
        self.assertEqual(await self.where(generation=2), Destination(BRUNO, NORTE, computer))
        self.assertIs(await self.where(generation=3), Refusal.OLD_CONNECTION)

    async def test_the_same_proven_account_is_still_another_generation(self):
        """A conta provada mantém os vínculos, mas o evento de antes foi aceito por uma autorização que acabou."""
        self.query("UPDATE bling_connections SET account_id = 'conta-1'")
        await self.store()
        await self.person()
        _, _, computer = await self.computer()
        self.reconnect("conta-1")
        self.assertIs(await self.where(generation=1), Refusal.OLD_CONNECTION)
        self.assertEqual((await self.where(generation=2)).computer_id, computer)

    async def test_one_person_one_unit_one_computer(self):
        self.assertIs(await self.where(), Refusal.UNKNOWN_STORE)
        await self.store()
        self.assertIs(await self.where(), Refusal.UNKNOWN_PERSON)
        await self.person()
        self.assertIs(await self.where(), Refusal.NO_COMPUTER)
        _, _, computer = await self.computer()
        self.assertEqual(await self.where(), Destination(FABIO, DEPOSITO, computer))
        self.assertIs(await self.where(company=B), Refusal.UNKNOWN_STORE)  # os mesmos códigos, em outra empresa
        self.assertIs(await self.where(seller=None), Refusal.UNKNOWN_PERSON)
        self.assertIs(await self.where(seller="7", operator="9"), Refusal.UNKNOWN_PERSON)
        await self.person(BRUNO, "9", OPERATOR)
        self.assertIs(await self.where(seller="7", operator="9"), Refusal.MANY_PEOPLE)
        await self.person(FABIO, "10", OPERATOR)
        self.assertEqual((await self.where(seller="7", operator="10")).user_id, FABIO)

    async def test_two_computers_are_never_a_choice(self):
        await self.store()
        await self.person()
        first = await self.computer()
        second = await self.computer()
        self.assertIs(await self.where(), Refusal.MANY_COMPUTERS)
        await self.leave(first[0])
        self.assertEqual((await self.where()).computer_id, second[2])

    async def test_anything_that_ended_refuses(self):
        await self.store()
        await self.store("105", NORTE)
        await self.person()
        session, token, computer = await self.computer()
        self.assertIs(await self.where("105"), Refusal.OUT_OF_UNIT)
        self.age(session, idle=61, total=61)
        self.assertIs(await self.where(), Refusal.NO_COMPUTER)  # ninguém está usando aquele computador
        await self.leave(session)
        again = await self.enter(FABIO, A)
        self.assertIs(await self.where(), Refusal.NO_COMPUTER)  # entrou, mas o computador ainda não se apresentou
        await self.present(again, token)
        self.assertEqual((await self.where()).computer_id, computer)
        self.reconnect()
        self.assertIs(await self.where(generation=2), Refusal.CONFIRM_AGAIN)
        await self.store(generation=2)
        self.assertIs(await self.where(generation=2), Refusal.CONFIRM_AGAIN)
        await self.person(generation=2)
        self.assertEqual((await self.where(generation=2)).computer_id, computer)
        self.query("UPDATE computers SET expires_at = now()")
        self.assertIs(await self.where(generation=2), Refusal.NO_COMPUTER)
        self.query("UPDATE bling_connections SET status = 'reconnect', ended_at = now()")
        self.assertIs(await self.where(), Refusal.NO_CONNECTION)

    async def test_changing_units_moves_nobody_silently(self):
        await self.store()
        await self.person()
        await self.computer()
        await team.change_access(
            self.database, identity(ANA), FABIO, self.version(FABIO), Desired(Role.SELLER, frozenset({NORTE}))
        )
        self.assertIs(await self.where(), Refusal.OUT_OF_UNIT)
        self.assertEqual(self.value("SELECT end_reason FROM computers"), "access_ended")


class RouteTests(SessionRouteTestCase, LinkTestCase):
    async def test_the_whole_way_through_the_routes(self):
        owner, seller = await self.signed_in(), await self.signed_in(FABIO, A)
        answer = await owner.get("/equipe/vinculos")
        self.assertEqual(answer.json()["conexao"], {"ativa": True, "geracao": 1, "conta_comprovada": False})
        body = {"codigo": "101", "id_unidade": str(DEPOSITO), "geracao": 1}
        self.assertEqual((await owner.post("/equipe/vinculos/lojas", **body)).status_code, 200)
        self.refused(await owner.post("/equipe/vinculos/lojas", **body | {"geracao": 9}), 409, "nao_se_aplica")
        self.refused(await owner.post("/equipe/vinculos/lojas", **body | {"id_unidade": str(NORTE)}), 422, "corrigir")
        person = {"tipo": "seller", "codigo": "7", "id_pessoa": str(FABIO), "geracao": 1}
        self.assertEqual((await owner.post("/equipe/vinculos/pessoas", **person)).status_code, 200)
        for method, path in (("GET", "/equipe/vinculos"), ("GET", "/equipe/computadores")):
            self.refused(await seller.send(method, path), 403, "sem_permissao")

        self.assertEqual((await seller.post("/sessao/computador")).json()["situacao"], "unknown")
        asked = await self.http.post(
            "/sessao/computador/pedido",
            json={"nome": "Caixa 1"},
            headers={
                "cookie": f"__Host-sessao={seller.code}",
                "origin": "http://bling-ai.localhost:8000",
                CONTEXT_HEADER: context_of(seller.code),
            },
        )
        header = asked.headers["set-cookie"]
        self.assertRegex(
            header, rf"^{COMPUTER_COOKIE}=[\w-]{{43}}; HttpOnly; Max-Age=15552000; Path=/; SameSite=strict; Secure$"
        )
        token = header.split("=", 1)[1].split(";")[0]
        self.assertNotIn(token, asked.text)
        self.assertEqual(self.value("SELECT count(*) FROM computers WHERE token_hash = %s", hash_token(token)), 1)
        line = (await owner.get("/equipe/computadores")).json()[0]
        self.assertEqual((line["situacao"], line["pessoa"], line["unidade"]), ("pending", "Fábio Exemplo", None))
        path = f"/equipe/computadores/{line['id']}"
        self.assertEqual((await owner.post(f"{path}/autorizacao", id_unidade=str(DEPOSITO))).status_code, 200)
        cookies = {
            "cookie": f"__Host-sessao={seller.code}; {COMPUTER_COOKIE}={token}",
            "origin": "http://bling-ai.localhost:8000",
            CONTEXT_HEADER: context_of(seller.code),
        }
        shown = (await self.http.post("/sessao/computador", headers=cookies)).json()
        self.assertEqual((shown["situacao"], shown["unidade"]), ("authorized", "Depósito"))
        found = (await owner.get("/equipe/vinculos")).json()
        for kind in ("lojas", "pessoas"):
            self.assertEqual(
                (await owner.post(f"/equipe/vinculos/{kind}/{found[kind][0]['id']}/remocao")).status_code, 200
            )
        left = await self.http.post("/sessao/computador/remocao", headers=cookies)
        self.assertEqual(left.json(), {"resultado": "retirado"})
        self.assertIn("Max-Age=0", left.headers["set-cookie"])
        self.refused(await owner.post(f"{path}/remocao"), 403, "sem_permissao")

    async def test_a_unit_is_refused_before_anything_is_asked(self):
        """Da empresa, de outra ou inexistente: a mesma resposta, sem o Bling e sem o modelo."""
        await self.store()
        owner, manager = await self.signed_in(), await self.signed_in(BRUNO)
        period = "data_inicial=2026-12-01&data_final=2026-12-02"
        paths = f"/pedidos/vendas?{period}", f"/pedidos/vendas/total?{period}", "/pedidos/vendas/1001?"
        answers = set()
        with patch("app.routers.chat.propose_query") as model, patch.object(self.connections, "of") as bling:
            for place in (DEPOSITO, SUL, uuid.uuid4()):
                for path in paths:
                    answers.add((await owner.get(f"{path}&unidade={place}")).text)
                    self.refused(await manager.get(f"{path}&unidade={place}"), 403, "sem_permissao")
                answers.add((await owner.post("/chat", mensagem="Quantos?", unidade=str(place))).text)
                await manager.post("/chat", mensagem="Quantos?", unidade=str(place))
        self.assertEqual((model.mock_calls, bling.mock_calls), ([], []))
        self.assertEqual(len(answers), 1)
        self.assertIn("ainda não estão separados por unidade", answers.pop())
        view = (await owner.get("/sessao")).json()
        self.assertEqual(view["recorte"], {"empresa_toda": True, "unidades": []})
        self.assertIsNone((await manager.get("/sessao")).json()["recorte"])

    async def test_only_mapped_and_reachable_units_would_be_offered(self):
        """Como seria com um conector que filtrasse por loja. Hoje nenhum filtra."""
        await self.store()
        await self.store("102")
        await self.store("105", NORTE)
        with patch.object(codes, "SEPARATES_UNITS", frozenset({Connector.BLING_MCP})):
            names = {}
            for who, company in ((ANA, A), (BRUNO, A), (FABIO, A), (DAVI, B)):
                units_found = await links.selectable_units(self.database, identity(who, company))
                names[who] = [found.name for found in units_found]
            self.assertEqual(names, {ANA: ["Depósito", "Norte"], BRUNO: ["Norte"], FABIO: ["Depósito"], DAVI: []})
            self.reconnect()
            self.assertEqual(await links.selectable_units(self.database, identity(ANA)), [])

    async def test_changes_need_a_recent_password(self):
        owner = await self.signed_in()
        self.age(owner.code, total=11)
        some = uuid.uuid4()
        for path in (
            "vinculos/lojas",
            f"vinculos/lojas/{some}/remocao",
            "vinculos/pessoas",
            f"vinculos/pessoas/{some}/remocao",
            f"computadores/{some}/autorizacao",
        ):
            body = {"codigo": "1", "id_unidade": str(DEPOSITO), "geracao": 1, "tipo": "seller", "id_pessoa": str(FABIO)}
            self.refused(await owner.post(f"/equipe/{path}", **body), 403, "confirmar_senha")


if __name__ == "__main__":
    unittest.main()
