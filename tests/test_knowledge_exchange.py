"""Os dois arquivos que vão para a base: contribuições da equipe e catálogo. Os campos vêm do contrato da base."""

import json
import unittest
import uuid
from datetime import UTC, datetime

from app.access.team import TeamRefused
from app.knowledge import contributions
from app.knowledge.catalog import SCHEMA, CatalogProduct, export
from app.knowledge.contributions import FORMS, TARGETS, Kind, author_of, written
from tests.knowledge_shelf import FIXTURES

CONTRACT = json.loads((FIXTURES / "exchange.json").read_text(encoding="utf-8"))
TARGET = {"target_type", "target_id"}  # quem os preenche é a tela, a partir do registro
NOW = datetime(2026, 12, 29, 12, tzinfo=UTC)
SAMPLES = {
    Kind.PART: {"part_name": "Bomba", "part_brand": "Syn Alfa", "part_code": "0012"},
    Kind.MODEL: {"brand": "Syn Alfa", "model_code": "LAV-0012"},
    Kind.COMPATIBILITY: {
        "brand": "Syn Alfa", "model_code": "LAV-0012", "part_name": "Bomba", "part_brand": "Syn Alfa",
        "oem_code": "0012", "conditions_note": "Só 127 V.",
    },
    Kind.EQUIVALENCE: {
        "source_part_brand": "Syn Alfa", "source_part_code": "1", "target_part_brand": "Syn Beta",
        "target_oem_code": "2", "relation_type": "supersedes", "condition_details": "Nenhuma.",
        "is_bidirectional": True, "is_conditional": False,
    },
    Kind.ERROR: {"brand": "Syn Alfa", "error_code": "E21", "symptom_summary": "Drenagem."},
    Kind.REPORT: {"symptom": "Não drena.", "result": "Troca do filtro resolveu."},
    Kind.CORRECTION: {"target_type": "part", "target_id": str(uuid.UUID(int=1)), "problem": "Tensão trocada."},
}  # fmt: skip


class ContributionFieldsTests(unittest.TestCase):
    known = CONTRACT["teseu-kb/contributions@1"]

    def test_the_schema_name_is_the_same(self):
        self.assertIn(contributions.SCHEMA, CONTRACT)
        self.assertEqual({one.value for one in Kind}, set(self.known["kinds"]))

    def test_no_form_has_a_field_the_base_refuses(self):
        for kind, form in FORMS.items():
            theirs = self.known["kinds"][kind.value]
            ours = {one.name for one in form.fields} | (
                {"target_type", "target_id"} if kind is Kind.CORRECTION else set()
            )
            with self.subTest(kind):
                self.assertLessEqual(ours, set(theirs["fields"]))
                asked = {one.name for one in form.fields if one.required}
                self.assertLessEqual(set(theirs["required"]) - TARGET, asked)

    def test_a_complete_form_of_each_kind_is_accepted(self):
        self.assertEqual(set(SAMPLES), set(Kind))
        for kind, content in SAMPLES.items():
            with self.subTest(kind):
                found = written(kind, "washing_machine", content, "Etiqueta da peça.")
                self.assertLessEqual(set(self.known["kinds"][kind.value]["required"]), set(found.content))
                self.assertNotIn("is_conditional", found.content)  # “não” é o mesmo que não dizer

    def test_what_is_written_is_cleaned_and_codes_are_kept(self):
        content = SAMPLES[Kind.PART] | {"part_name": " Bomba\u202e \n de  água", "part_code": "00-12 A"}
        found = written(Kind.PART, "washing_machine", content, "Medida\tna bancada.")
        self.assertEqual((found.content["part_name"], found.content["part_code"]), ("Bomba de água", "00-12 A"))
        self.assertEqual(found.evidence, "Medida na bancada.")

    def test_personal_data_never_leaves(self):
        for evidence in ("CPF 123.456.789-09", "ligar 11 98888-7777", "ana@exemplo.com", "endereço: Rua Fictícia"):
            with self.subTest(evidence), self.assertRaises(TeamRefused):
                written(Kind.PART, "washing_machine", SAMPLES[Kind.PART], evidence)
        written(Kind.PART, "washing_machine", SAMPLES[Kind.PART], "PNC 900277001 e código 0012345678.")

    def test_the_author_is_a_stable_code(self):
        company, person = uuid.UUID(int=1), uuid.UUID(int=2)
        self.assertEqual(author_of(company, person), author_of(company, person))
        self.assertNotEqual(author_of(company, person), author_of(uuid.UUID(int=3), person))
        self.assertRegex(author_of(company, person), r"\A[0-9a-f]{16}\Z")

    def test_every_target_is_one_of_the_records(self):
        self.assertEqual(len(TARGETS), 6)


class CatalogTests(unittest.TestCase):
    known = CONTRACT["teseu-kb/bling-catalog@1"]

    def product(self, number: int, **changes) -> CatalogProduct:
        values = {"id": str(number), "sku": f"SKU-{number}", "title": f"Peça fictícia {number}", "active": True}
        return CatalogProduct(**(values | changes))

    def rows(self, *products: CatalogProduct):
        content, report = export(products, NOW)
        sent = json.loads(content)
        self.assertEqual((sent["schema"], sent["exported_at"]), (SCHEMA, NOW.isoformat()))
        return sent["products"], report

    def test_only_the_fields_of_the_contract(self):
        whole = self.product(
            1, brand="Syn Alfa", category="Bombas", manufacturer_code="0012-A", gtin="07891000315507", ncm="84137090"
        )
        (one, bare), _ = self.rows(whole, self.product(2, active=False))
        self.assertEqual(set(one), set(self.known["fields"]))
        self.assertEqual(set(bare), set(self.known["required"]))
        self.assertEqual(
            (one["codigo_fabricante"], one["gtin"], bare["situacao"]), ("0012-A", "07891000315507", "inativo")
        )

    def test_a_repeated_sku_a_blank_field_and_a_person_are_held(self):
        rows, report = self.rows(
            self.product(1), self.product(2, sku="SKU-1"), self.product(3, title=" "),
            self.product(4, title="Bomba, cliente: Fulano"), self.product(5),
        )  # fmt: skip
        self.assertEqual([one["sku"] for one in rows], ["SKU-5"])
        self.assertEqual(report.held, {"sku_repetido": 2, "campo_obrigatorio_vazio": 1, "dado_pessoal": 1})

    def test_the_same_code_is_only_a_doubt_with_the_same_brand(self):
        same = {"brand": "Syn Alfa", "manufacturer_code": "0012-A"}
        rows, report = self.rows(
            self.product(1, **same), self.product(2, brand="SYN ALFA", manufacturer_code="0012A"),
            self.product(3, brand="Syn Beta", manufacturer_code="0012-A"), self.product(4, manufacturer_code="0012-A"),
            self.product(5, gtin="7891000315507"), self.product(6, gtin="7891000315507"),
        )  # fmt: skip
        self.assertEqual(len(rows), 6)  # nada é descartado: quem decide é uma pessoa
        self.assertEqual(report.possible_duplicates, [("SKU-1", "SKU-2"), ("SKU-5", "SKU-6")])

    def test_a_number_or_a_date_without_zone_is_refused(self):
        with self.assertRaises(ValueError):
            export([self.product(1, manufacturer_code=12)], NOW)
        with self.assertRaises(ValueError):
            export([], NOW.replace(tzinfo=None))


if __name__ == "__main__":
    unittest.main()
