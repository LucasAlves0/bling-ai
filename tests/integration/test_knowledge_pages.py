"""A busca, a consulta sem IA, os candidatos separados e o que acontece com a base desligada ou vencida."""

import contextlib
import io
import unittest
from unittest.mock import patch

from access_support import identity
from knowledge_support import KnowledgeTestCase
from session_support import ANA, FABIO, A
from sqlalchemy import text

from app.access.context import company_transaction
from app.knowledge import __main__ as command
from app.knowledge import published as standing
from app.knowledge.contract import Channel
from app.routers import knowledge as routes


class PageTests(KnowledgeTestCase):
    async def test_search_finds_the_exact_code_first(self):
        await self.published()
        tab = await self.page(FABIO)
        found = await self.got(tab, "/busca?texto=0012345678")
        self.assertIn("base", (await tab.get("/sessao")).json()["pode"])
        self.assertEqual([one["marca"] for one in found["registros"]], ["Syn Alfa", "Syn Beta"])
        self.assertTrue(all(one["exato"] for one in found["registros"]))
        near = await self.got(tab, "/busca?texto=012345678")
        self.assertEqual((near["registros"], near["parecidos"]), ([], ["12345678", "0012345678"]))
        words = await self.got(tab, "/busca?texto=bombas%20de%20escoamento")
        self.assertEqual([one["codigo"] for one in words["registros"]], ["0012345678"])
        for odd in ("%25%25", "%27%3B--", "%20", "%26%7C%21%28"):  # %, aspas e operadores são só texto
            await self.got(tab, f"/busca?texto={odd}")

    async def test_the_form_gives_the_same_answer_as_the_chat(self):
        await self.published()
        found = await self.sent(
            await self.page(FABIO), "/consulta", assunto="compatibilidade", codigo="AFT-900", modelo="lav 0012",
            marca="Syn Alfa", tensao="127V",
        )  # fmt: skip
        self.assertEqual(found["resultado"], "com_condicao")
        self.assertTrue(found["fontes"])

    async def test_an_answer_read_during_a_change_is_not_shown(self):
        await self.published()
        tab = await self.page(FABIO)
        read = routes.answers.answer

        async def replaced_meanwhile(shelf, asked):
            found = await read(shelf, asked)
            await self.published("second")
            return found

        with patch.object(routes.answers, "answer", replaced_meanwhile):
            answer = await tab.post("/base-tecnica/consulta", assunto="peca", codigo="AFT-900")
        self.assertEqual(answer.status_code, 409, answer.text)
        self.assertIn("mudou durante a consulta", answer.text)

    async def test_the_command_receives_and_tells_what_is_in_force(self):
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            self.assertTrue(await command.work(self.worker, "status", self.knowledge))
            self.publisher.publish("first")
            self.assertTrue(await command.work(self.worker, "refresh", self.knowledge))
            self.assertTrue(await command.work(self.worker, "status", self.knowledge))
            self.publisher.publish("first", minutes_ago=60)
            self.assertFalse(await command.work(self.worker, "refresh", self.knowledge))
        for expected in ("Verificados: nada em vigor", "Verificados: recebida", "parts=6", "(ROLLBACK)"):
            self.assertIn(expected, said.getvalue())

    async def test_candidates_are_only_for_who_curates(self):
        await self.published("exploratory")
        ana, fabio = await self.page(ANA), await self.page(FABIO)
        self.assertEqual((await fabio.get("/base-tecnica/candidatos")).status_code, 403)
        self.assertFalse((await self.got(fabio, ""))["exploratorio"])
        found = await self.got(ana, "/candidatos")
        self.assertEqual(len(found["candidatos"]), 4)
        self.assertLessEqual({one["tipo"] for one in found["candidatos"]}, {"model", "variant", "part"})
        self.assertEqual(
            [one["rotulo"] for one in (await self.got(ana, "/candidatos?texto=LAV-0078"))["candidatos"]],
            ["LAV-0078 900277009"],
        )
        self.use(self.knowledge_of(exploratory_folder=None))
        self.assertEqual((await ana.get("/base-tecnica/candidatos")).status_code, 409)
        # O banco também não os mostra a quem vende, mesmo que uma rota errasse.
        self.assertEqual(await self.seen_by(FABIO, "knowledge_candidates"), 0)
        self.assertEqual(await self.seen_by(ANA, "knowledge_candidates"), 4)

    async def seen_by(self, person, table: str) -> int:
        async with company_transaction(self.database, identity(person, A)) as operation:
            return await operation.session.scalar(text(f"SELECT count(*) FROM {table}"))  # noqa: S608

    async def test_off_means_off(self):
        await self.published()
        self.use(self.knowledge_of(enabled=False))
        tab = await self.page(ANA)
        shown = await self.got(tab, "")
        self.assertEqual((shown["ligada"], shown["publicacao"]), (False, None))
        self.assertNotIn("base", (await tab.get("/sessao")).json()["pode"])
        for path in ("/busca?texto=x", "/contribuicoes", "/candidatos"):
            self.assertEqual((await tab.get(f"/base-tecnica{path}")).status_code, 409)

    async def test_an_expired_publication_stops_before_the_worker_notices(self):
        await self.published()
        self.query("UPDATE knowledge_publications SET published_at = now() - interval '2 days', "
                   "expires_at = now() - interval '1 second'")  # fmt: skip
        self.assertEqual((await (await self.page(ANA)).get("/base-tecnica/busca?texto=LAV-0012")).status_code, 409)
        async with self.database.transaction() as session:
            self.assertIsNone(await standing.current(session, Channel.VERIFIED))


if __name__ == "__main__":
    unittest.main()
