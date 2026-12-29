"""O que a equipe propõe: quem escreve, quem decide, o histórico, o alcance e o arquivo para a base."""

import json
import unittest
import uuid

from access_support import BRUNO, DAVI, identity
from knowledge_support import KnowledgeTestCase
from session_support import ANA, FABIO, A, B
from sqlalchemy import text

from app.access.context import company_transaction
from app.database.errors import DatabaseFailure

FITS = {
    "tipo": "compatibility",
    "aparelho": "washing_machine",
    "conteudo": {
        "brand": "Syn Alfa", "model_code": "LAV-0012", "part_name": "Bomba fictícia", "part_brand": "Syn Beta",
        "part_code": "00-77 A", "part_voltage": "127V", "conditions_note": "Só na versão 02.", "pnc": "",
    },
    "evidencia": "Etiqueta da peça retirada, conferida na bancada.",
}  # fmt: skip
PATH = "/contribuicoes"


class ContributionTests(KnowledgeTestCase):
    async def offered(self, tab, **changes) -> str:
        return (await self.sent(tab, PATH, **(FITS | changes)))["id"]

    async def listed(self, tab, more: str = "") -> list[dict]:
        return (await self.got(tab, f"{PATH}{more}"))["contribuicoes"]

    async def decide(self, tab, one: str, status: int = 200, **more):
        return await self.sent(tab, f"{PATH}/{one}/decisao", status, **({"vista": 1, "decisao": "accepted"} | more))

    async def test_from_the_counter_to_the_file(self):
        fabio, ana = await self.page(FABIO), await self.page(ANA)
        one = await self.offered(fabio)
        (mine,) = await self.listed(fabio)
        self.assertEqual((mine["situacao"], mine["versao"], mine["minha"]), ("waiting", 1, True))
        self.assertNotIn("pnc", mine["conteudo"])  # um campo vazio não vira informação
        self.assertEqual((await self.got(ana, ""))["esperando"], 1)
        await self.decide(ana, one, 422, decisao="returned")  # sem dizer por quê
        await self.decide(ana, one, decisao="returned", motivo="Falta a tensão do aparelho.")
        fixed = FITS | {"conteudo": FITS["conteudo"] | {"variant_voltage": "127V"}}
        await self.sent(fabio, f"{PATH}/{one}/correcao", vista=1, **fixed)
        await self.decide(ana, one, 409)  # a versão que a tela mostrava não é mais a atual
        await self.decide(ana, one, vista=2)
        (seen,) = await self.listed(ana, "?todas=true&situacao=accepted")
        self.assertEqual(
            [(step["versao"], step["decisao"]) for step in seen["historico"]],
            [(1, None), (1, "returned"), (2, None), (2, "accepted")],
        )
        answer = await ana.post(f"/base-tecnica{PATH}/exportacao")
        self.assertEqual(answer.headers["cache-control"], "no-store")
        sent = answer.json()
        (item,) = sent["contributions"]
        self.assertEqual((sent["schema"], item["id"], item["kind"]), ("teseu-kb/contributions@1", one, "compatibility"))
        self.assertEqual(item["payload"]["part_code"], "00-77 A")
        for person in (str(FABIO), self.value("SELECT name FROM users WHERE id = %s", FABIO), self.email(FABIO)):
            self.assertNotIn(person, answer.text)
        # O que já saiu não muda mais, e só sai de novo se for pedido.
        await self.decide(ana, one, 409, vista=2, decisao="rejected", motivo="Tarde demais.")
        self.assertEqual((await ana.post(f"/base-tecnica{PATH}/exportacao")).status_code, 422)
        again = (await ana.post(f"/base-tecnica{PATH}/exportacao", novamente=True)).json()
        self.assertEqual(again["contributions"], sent["contributions"])
        actions = self.query("SELECT DISTINCT action FROM audit_events WHERE action LIKE 'contribution.%%'")
        self.assertEqual(
            {name for (name,) in actions},
            {f"contribution.{done}" for done in ("submitted", "reviewed", "corrected", "exported")},
        )
        self.assertNotIn("Etiqueta da peça", str(self.query("SELECT * FROM audit_events")))

    async def test_nothing_accepted_here_answers_a_question(self):
        await self.published()
        fabio, ana = await self.page(FABIO), await self.page(ANA)
        await self.decide(ana, await self.offered(fabio))
        self.assertEqual((await self.got(fabio, "/busca?texto=00-77%20A"))["registros"], [])

    async def test_each_person_reaches_only_what_is_theirs(self):
        fabio, bruno = await self.page(FABIO), await self.page(BRUNO)
        one = await self.offered(fabio)
        self.assertEqual((await fabio.get(f"/base-tecnica{PATH}?todas=true")).status_code, 403)
        self.assertEqual(
            (await fabio.post(f"/base-tecnica{PATH}/{one}/decisao", vista=1, decisao="accepted")).status_code, 403
        )
        self.assertEqual((await fabio.post(f"/base-tecnica{PATH}/exportacao")).status_code, 403)
        davi = await self.page(DAVI, B)  # proprietário de outra empresa
        self.assertEqual(await self.listed(davi, "?todas=true"), [])
        await self.decide(davi, one, 409)
        await self.sent(davi, f"{PATH}/{one}/retirada", 409, vista=1)
        if not (await self.got(bruno, ""))["curadoria"]:
            self.assertEqual(await self.listed(bruno), [])
        await self.sent(bruno, f"{PATH}/{one}/retirada", 409, vista=1)  # nem quem cuida retira a de outra pessoa
        await self.sent(fabio, f"{PATH}/{one}/retirada", vista=1)
        await self.decide(await self.page(ANA), one, 409)

    async def test_the_database_decides_the_same_without_the_routes(self):
        one = await self.offered(await self.page(FABIO))
        for person, company, call in (
            (FABIO, A, f"SELECT review_contribution('{one}', 1, 'accepted', NULL)"),
            (FABIO, A, "SELECT export_contributions(10, true)"),
            (FABIO, A, "UPDATE knowledge_contributions SET state = 'accepted'"),
            (ANA, A, "DELETE FROM knowledge_contribution_versions"),
        ):
            with self.subTest(call), self.assertRaises(DatabaseFailure):
                async with company_transaction(self.database, identity(person, company)) as operation:
                    await operation.session.execute(text(call))
        async with company_transaction(self.database, identity(DAVI, B)) as operation:
            seen = await operation.session.scalar(text("SELECT count(*) FROM knowledge_contribution_versions"))
        self.assertEqual((seen, self.value("SELECT state FROM knowledge_contributions")), (0, "waiting"))

    async def test_what_cannot_be_checked_is_refused_with_a_reason(self):
        tab = await self.page(FABIO)
        content = FITS["conteudo"]
        for changes, said in (
            ({"evidencia": " "}, "como você sabe"),
            ({"conteudo": content | {"part_code": ""}}, "ao menos um código"),
            ({"conteudo": content | {"brand": ""}}, "Marca do aparelho"),
            ({"conteudo": content | {"part_voltage": "380V"}}, "Tensão da peça"),
            ({"conteudo": content | {"price": "10"}}, "Recarregue"),
            ({"conteudo": content | {"part_code": "---"}}, "letras ou números"),
            ({"aparelho": "foguete"}, "tipo de aparelho"),
            ({"evidencia": "Cliente: Maria"}, "Retire nomes"),
            ({"evidencia": "Falar com (11) 98888-7777"}, "Retire nomes"),
            ({"evidencia": "fulano@exemplo.com"}, "Retire nomes"),
            ({"evidencia": "x" * 601}, "600 letras"),
        ):
            with self.subTest(said):
                self.assertIn(said, (await self.sent(tab, PATH, 422, **(FITS | changes)))["detail"])
        self.assertEqual(
            (await tab.post(f"/base-tecnica{PATH}", **(FITS | {"conteudo": {"part_code": 77}}))).status_code, 422
        )
        self.assertEqual(self.value("SELECT count(*) FROM knowledge_contributions"), 0)

    async def test_a_correction_needs_a_record_in_force(self):
        await self.published()
        tab = await self.page(FABIO)
        (part,) = (await self.got(tab, "/busca?texto=W-7700"))["registros"]
        wrong = {"tipo": "correction", "aparelho": "washing_machine", "evidencia": "Conferido na bancada."}
        content = {"target_type": "part", "target_id": part["id"], "problem": "A tensão está trocada."}
        await self.sent(tab, PATH, **wrong, conteudo=content)
        (shown,) = (await self.got(tab, PATH))["contribuicoes"]
        self.assertIn("W-7700, Syn Alfa", shown["registro"])
        for changed in ({"target_id": str(uuid.uuid4())}, {"target_type": "compatibility"}, {"target_id": "x"}):
            await self.sent(tab, PATH, 422, **wrong, conteudo=content | changed)
        await self.published("second")  # nela, a peça foi revogada
        (shown,) = (await self.got(tab, PATH))["contribuicoes"]
        self.assertIsNone(shown["registro"])

    async def test_a_day_has_a_limit(self):
        tab = await self.page(FABIO)
        await self.offered(tab)
        self.query(
            "INSERT INTO knowledge_contributions (company_id, author_id, kind, category, created_at, updated_at) "
            "SELECT company_id, author_id, kind, category, now(), now() FROM knowledge_contributions, "
            "generate_series(1, 49)"
        )
        self.assertIn("50 contribuições", (await self.sent(tab, PATH, 422, **FITS))["detail"])
        self.query("DELETE FROM knowledge_contributions c WHERE NOT EXISTS (SELECT FROM "
                   "knowledge_contribution_versions v WHERE v.contribution_id = c.id)")  # fmt: skip

    async def test_the_file_has_only_the_fields_the_base_knows(self):
        """A mesma lista de app/knowledge/contributions.py é comparada com o esquema da base nos testes sem banco."""
        fabio, ana = await self.page(FABIO), await self.page(ANA)
        await self.decide(ana, await self.offered(fabio))
        (item,) = json.loads((await ana.post(f"/base-tecnica{PATH}/exportacao")).content)["contributions"]
        self.assertEqual(
            set(item),
            {"id", "kind", "author", "submitted_at", "appliance_category", "payload", "evidence_note"},
        )
        self.assertRegex(item["author"], r"\A[0-9a-f]{16}\Z")


if __name__ == "__main__":
    unittest.main()
