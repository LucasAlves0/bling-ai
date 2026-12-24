"""O nome, as preferências e o apelido da sessão: só da própria pessoa, com PostgreSQL real."""

import asyncio
import unittest

import psycopg
from access_support import HUGO
from factor_support import FactorTestCase
from invitation_support import SETTINGS
from session_support import ANA, FABIO, A, B
from test_session_routes import SessionRouteTestCase

from app.access import own_account, sessions
from app.access.own_account import NameChangedElsewhere, NameRefused, Preferences
from app.access.sessions import SessionIncomplete, Step
from app.config import AdminDatabase
from app.database.errors import DatabaseFailure


class ProfileTestCase(FactorTestCase):
    factor_required = False

    def name_of(self, person) -> str:
        return self.value("SELECT name FROM users WHERE id = %s", person)

    async def rename(self, token: str, name: str, previous: str | None = None) -> str:
        return await own_account.change_name(self.database, SETTINGS, token, name, previous or self.name_of(ANA))

    async def save(self, token: str, theme=None, enter_sends=None) -> Preferences:
        return await own_account.save_preferences(self.database, SETTINGS, token, theme, enter_sends)

    async def read(self, token: str) -> Preferences:
        return await own_account.read_preferences(self.database, SETTINGS, token)

    async def label(self, token: str, label: str) -> str | None:
        return await own_account.label_session(self.database, SETTINGS, token, label)


class NameTests(ProfileTestCase):
    async def test_change_is_recorded_without_the_names(self):
        token = await self.enter(ANA)
        others = self.query("SELECT id, name FROM users WHERE id <> %s ORDER BY id", ANA)
        self.assertEqual(await self.rename(token, "  Ana Souza  "), "Ana Souza")
        self.assertEqual(self.name_of(ANA), "Ana Souza")
        self.assertEqual(self.query("SELECT id, name FROM users WHERE id <> %s ORDER BY id", ANA), others)
        event = "SELECT count(*), min(user_id::text), min(outcome) FROM account_events WHERE action = %s"
        self.assertEqual(self.query(event, "profile.name_changed"), [(1, str(ANA), "succeeded")])
        # Salvar o mesmo nome não é uma mudança.
        await self.rename(token, "Ana Souza")
        self.assertEqual(self.query(event, "profile.name_changed")[0][0], 1)

    async def test_a_forgotten_screen_does_not_undo_the_change_made_elsewhere(self):
        here, phone = await self.enter(ANA), await self.enter(ANA)
        seen = self.name_of(ANA)
        await self.rename(here, "Ana Souza", seen)
        with self.assertRaises(NameChangedElsewhere) as refused:
            await self.rename(phone, "Ana Lima", seen)
        self.assertEqual((refused.exception.current, self.name_of(ANA)), ("Ana Souza", "Ana Souza"))

    async def test_two_changes_at_once_keep_one(self):
        tokens = [await self.enter(ANA) for _ in range(4)]
        seen = self.name_of(ANA)
        asked = [self.rename(token, f"Ana {number}", seen) for number, token in enumerate(tokens)]
        results = await asyncio.gather(*asked, return_exceptions=True)
        saved = [result for result in results if isinstance(result, str)]
        self.assertEqual((len(saved), self.name_of(ANA)), (1, saved[0]))
        self.assertTrue(all(isinstance(r, NameChangedElsewhere) for r in results if not isinstance(r, str)))

    async def test_what_is_not_a_name(self):
        token = await self.enter(ANA)
        before = self.name_of(ANA)
        for name in ("", "   ", "A", "x" * 121, "Ana\u202egpj", "Ana\nSouza", "Ana\x00"):
            with self.subTest(name=name), self.assertRaises(NameRefused):
                await self.rename(token, name)
        self.assertEqual(self.name_of(ANA), before)

    async def test_whoever_lost_the_session_changes_nothing(self):
        gone, old, choosing = await self.enter(ANA), await self.enter(ANA), await self.enter(FABIO)
        await sessions.close_session(self.database, SETTINGS, gone)
        self.age(old, idle=31, total=40)
        before = self.query("SELECT id, name FROM users ORDER BY id")
        for token in (gone, old, choosing, "x" * 43, ""):
            with self.subTest(token=token[:3]):
                with self.assertRaises(SessionIncomplete):
                    await self.rename(token, "Outra Pessoa")
                with self.assertRaises(SessionIncomplete):
                    await self.save(token, theme="dark")
                with self.assertRaises(SessionIncomplete):
                    await self.label(token, "Caixa 1")
        self.assertEqual(self.query("SELECT id, name FROM users ORDER BY id"), before)
        self.assertEqual(self.value("SELECT count(*) FROM user_preferences"), 0)

    async def test_session_ended_while_the_change_was_waiting(self):
        token = await self.enter(ANA)
        before = self.name_of(ANA)
        with psycopg.connect(**self.settings(AdminDatabase).connection("testes")) as busy:
            busy.execute("SELECT FROM users WHERE id = %s FOR UPDATE", [ANA])
            changing = asyncio.create_task(self.rename(token, "Ana Souza", before))
            await asyncio.sleep(0.3)
            busy.execute(
                "UPDATE sessions SET ended_at = clock_timestamp(), end_reason = 'access_changed' WHERE user_id = %s",
                [ANA],
            )
        with self.assertRaises(SessionIncomplete):
            await changing
        self.assertEqual(self.name_of(ANA), before)


class PreferenceTests(ProfileTestCase):
    async def test_they_follow_the_person_and_never_reach_another(self):
        ana, hugo = await self.enter(ANA), await self.enter(HUGO)
        self.assertEqual(await self.read(ana), Preferences("light", True))
        self.assertEqual(await self.save(ana, theme="dark"), Preferences("dark", True))
        self.assertEqual(await self.save(ana, enter_sends=False), Preferences("dark", False))
        self.assertEqual(await self.read(hugo), Preferences("light", True))
        await sessions.close_session(self.database, SETTINGS, ana)
        self.assertEqual(await self.read(ana), Preferences())  # o código antigo não lê mais nada
        self.assertEqual(await self.read(await self.enter(ANA)), Preferences("dark", False))

    async def test_they_are_the_same_in_every_company(self):
        await self.save(await self.enter(FABIO, A), theme="auto")
        self.assertEqual(await self.read(await self.enter(FABIO, B)), Preferences("auto", True))

    async def test_two_devices_changing_different_things(self):
        here, phone = await self.enter(ANA), await self.enter(ANA)
        await asyncio.gather(self.save(here, theme="dark"), self.save(phone, enter_sends=False))
        self.assertEqual(await self.read(here), Preferences("dark", False))

    async def test_database_refuses_an_unknown_theme(self):
        with self.assertRaises(DatabaseFailure):
            await self.save(await self.enter(ANA), theme="sepia")
        self.assertEqual(self.value("SELECT count(*) FROM user_preferences"), 0)


class LabelTests(ProfileTestCase):
    async def test_it_belongs_to_this_session_and_ends_with_it(self):
        here, there = await self.enter(ANA), await self.enter(ANA)
        self.assertEqual(await self.label(here, " Caixa 1 "), "Caixa 1")
        listed = await own_account.list_sessions(self.database, SETTINGS, there)
        self.assertEqual({(row.this_one, row.label) for row in listed}, {(True, None), (False, "Caixa 1")})
        await sessions.close_session(self.database, SETTINGS, here)
        again = await own_account.list_sessions(self.database, SETTINGS, await self.enter(ANA))
        self.assertEqual([row.label for row in again], [None, None])
        self.assertIsNone(await self.label(there, "  "))

    async def test_it_survives_a_new_code_and_grants_nothing(self):
        token = await self.enter(FABIO, A)
        await self.label(token, "Proprietário")
        chosen = await sessions.choose_company(self.database, SETTINGS, token, B)
        listed = await own_account.list_sessions(self.database, SETTINGS, chosen.token)
        self.assertEqual([(row.label, row.step) for row in listed], [("Proprietário", Step.READY)])
        self.assertEqual(
            self.value("SELECT role FROM company_memberships WHERE user_id = %s AND company_id = %s", FABIO, B),
            "manager",
        )

    async def test_limits(self):
        token = await self.enter(ANA)
        for label in ("x" * 41, "Caixa\u200b1", "Caixa\n1"):
            with self.subTest(label=label), self.assertRaises(NameRefused):
                await self.label(token, label)


class ProfileRouteTests(SessionRouteTestCase):
    async def test_whole_path_through_the_routes(self):
        owner = await self.signed_in()
        view = (await owner.get("/sessao")).json()
        self.assertEqual(view["preferencias"], {"tema": "light", "enter_envia": True})
        answer = await owner.post("/sessao/nome", nome="Ana Souza", nome_atual=view["nome"])
        self.assertEqual((answer.status_code, answer.json()), (200, {"nome": "Ana Souza"}))
        late = await owner.post("/sessao/nome", nome="Ana Lima", nome_atual=view["nome"])
        self.assertEqual(late.status_code, 409, late.text)
        self.assertEqual((await owner.post("/sessao/nome", nome="A", nome_atual="Ana Souza")).status_code, 422)
        answer = await owner.post("/sessao/preferencias", tema="dark")
        self.assertEqual(answer.json(), {"tema": "dark", "enter_envia": True})
        self.assertEqual((await owner.post("/sessao/preferencias", tema="sepia")).status_code, 422)
        self.assertEqual((await owner.post("/sessao/apelido", apelido="Caixa 1")).json(), {"apelido": "Caixa 1"})
        self.assertEqual((await owner.post("/sessao/apelido", apelido="x" * 41)).status_code, 422)
        self.assertEqual([item["apelido"] for item in (await owner.get("/sessao/abertas")).json()], ["Caixa 1"])
        view = (await owner.get("/sessao")).json()
        self.assertEqual((view["nome"], view["preferencias"]["tema"]), ("Ana Souza", "dark"))

    async def test_an_identifier_sent_by_the_browser_is_ignored(self):
        """Nenhuma das rotas aceita dizer de quem é a mudança: quem administra também só alcança a própria conta."""
        admin = await self.signed_in(HUGO)
        before = self.query("SELECT id, name FROM users WHERE id <> %s ORDER BY id", HUGO)
        mine = (await admin.get("/sessao")).json()["nome"]
        target = {"id": str(ANA), "usuario": str(ANA), "user_id": str(ANA), "email": "ana@demo.example"}
        await admin.post("/sessao/nome", nome="Hugo Lima", nome_atual=mine, **target)
        await admin.post("/sessao/preferencias", tema="dark", **target)
        await admin.post("/sessao/apelido", apelido="Caixa 1", **target)
        self.assertEqual(self.query("SELECT id, name FROM users WHERE id <> %s ORDER BY id", HUGO), before)
        self.assertEqual(self.query("SELECT user_id FROM user_preferences"), [(HUGO,)])
        self.assertEqual(self.query("SELECT DISTINCT user_id FROM sessions WHERE label IS NOT NULL"), [(HUGO,)])

    async def test_without_a_complete_session_nothing_is_answered(self):
        for browser, status_code, reason in (
            (self.tab(), 401, "sem_sessao"),
            (await self.signed_in(FABIO), 403, "escolher_empresa"),
        ):
            for path, body in (
                ("/sessao/nome", {"nome": "Outra Pessoa", "nome_atual": "x"}),
                ("/sessao/preferencias", {"tema": "dark"}),
                ("/sessao/apelido", {"apelido": "Caixa 1"}),
            ):
                with self.subTest(path=path, reason=reason):
                    self.refused(await browser.post(path, **body), status_code, reason)
        self.assertEqual(self.value("SELECT count(*) FROM user_preferences"), 0)

    async def test_nobody_sees_the_preferences_or_the_label_of_someone_else(self):
        ana, hugo = await self.signed_in(), await self.signed_in(HUGO)
        await ana.post("/sessao/preferencias", tema="dark")
        await ana.post("/sessao/apelido", apelido="Notebook da Ana")
        people = (await hugo.post("/equipe/pessoas/consulta")).text
        seen = people + (await hugo.get("/sessao")).text + (await hugo.get("/sessao/abertas")).text
        for private in ("Notebook da Ana", "dark"):
            self.assertNotIn(private, seen)


if __name__ == "__main__":
    unittest.main()
