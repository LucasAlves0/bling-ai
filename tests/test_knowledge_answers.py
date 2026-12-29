import unittest
from copy import deepcopy
from dataclasses import replace
from uuid import uuid4

from app.knowledge.answers import About, Answer, Asked, State, answer, hear
from tests.knowledge_shelf import MemoryShelf, published

PUMP, PUMP_220, SPARE = "0012345678", "0012345679", "AFT-900"
OURS = {"brand": "syn-alfa"}
FULL = {"model": "LAV-0012", "label": "900277001", "revision": "02", "voltage": "127V", **OURS}


class AnswersCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.shelf = MemoryShelf()

    async def ask(self, about: About, **said: str) -> Answer:
        return await answer(self.shelf, Asked(about, **said))

    def edited(self, change) -> None:
        data = published()
        change(data)
        self.shelf = MemoryShelf(data)


class FitsTests(AnswersCase):
    async def test_confirms_only_with_everything_the_record_requires(self) -> None:
        self.edited(lambda data: data["catalog"]["parts"].pop(3))  # sem a peça homônima da outra marca
        found = await self.ask(About.FITS, part=PUMP, **FULL)
        self.assertEqual(found.state, State.CONFIRMED)
        self.assertIn("PNC 900277001, versão 02, 127 V", found.text)
        self.assertIn(
            ("Fonte: compatibilidade", "Fonte ficticia do contrato"),
            [(claim, where.split(",")[0]) for claim, where in found.evidence],
        )
        self.assertNotIn("syn://", str(found))

    async def test_each_missing_fact_becomes_a_question(self) -> None:
        self.edited(lambda data: data["catalog"]["parts"].pop(3))
        for fact, words in (("label", "PNC"), ("revision", "versão")):
            with self.subTest(fact):
                found = await self.ask(About.FITS, part=PUMP, **{k: v for k, v in FULL.items() if k != fact})
                self.assertEqual(found.state, State.MISSING)
                self.assertIn(words, found.text)

    async def test_another_label_revision_or_voltage_is_never_confirmed(self) -> None:
        self.edited(lambda data: data["catalog"]["parts"].pop(3))
        for fact, value in (("label", "900277002"), ("revision", "03"), ("voltage", "220V")):
            with self.subTest(fact):
                found = await self.ask(About.FITS, part=PUMP, **{**FULL, fact: value})
                self.assertEqual(found.state, State.UNPROVEN)
                self.assertIn("não confirma", found.text)

    async def test_the_same_code_of_two_brands_asks_which_part_it_is(self) -> None:
        """O dono do aparelho não é necessariamente a marca da peça que está na mão."""
        found = await self.ask(About.FITS, part=PUMP, **FULL)
        self.assertEqual(found.state, State.MISSING)
        self.assertIn("Syn Alfa ou Syn Beta", found.text)

    async def test_the_same_model_of_two_brands_asks_the_brand(self) -> None:
        found = await self.ask(About.FITS, part=PUMP_220, model="LAV-0012")
        self.assertEqual(found.state, State.MISSING)
        self.assertIn("mais de uma marca", found.text)

    async def test_a_condition_is_part_of_the_answer(self) -> None:
        asked = {"part": SPARE, "model": "LAV-0012", **OURS}
        self.assertEqual((await self.ask(About.FITS, **asked)).state, State.MISSING)
        found = await self.ask(About.FITS, **asked, voltage="127V")
        self.assertEqual(found.state, State.CONDITIONAL)
        self.assertIn("encaixe do conector", found.text)
        self.assertEqual((await self.ask(About.FITS, **asked, voltage="220V")).state, State.UNPROVEN)

    def row(self, part: str) -> int:
        """O registro de compatibilidade da peça na LAV-0012, na prateleira em memória."""
        (owner,) = [one.id for one in self.shelf.records if one.kind == "part" and one.body["primary_code"] == part]
        return next(
            place for place, one in enumerate(self.shelf.records)
            if one.kind == "compatibility" and one.body["part_id"] == str(owner)
        )  # fmt: skip

    async def test_a_version_known_only_by_its_voltage_asks_for_it(self) -> None:
        """Sem etiqueta no registro, nada mais diria que ele vale só para o aparelho de 127 V."""
        body = self.shelf.records[self.row(SPARE)].body
        body |= {"technical_identifier": None, "identifier_type": None, "engineering_version": None}
        body |= {"part_voltage": "not_applicable", "variant_voltage": "127V"}
        asked = {"part": SPARE, "model": "LAV-0012", **OURS}
        found = await self.ask(About.FITS, **asked)
        self.assertEqual(found.state, State.MISSING)
        self.assertIn("tensão do aparelho", found.text)
        self.assertEqual((await self.ask(About.FITS, **asked, voltage="127V")).state, State.CONDITIONAL)
        for other in ("220V", "bivolt"):
            self.assertEqual((await self.ask(About.FITS, **asked, voltage=other)).state, State.UNPROVEN)

    async def test_the_condition_of_one_record_is_not_lost_to_another(self) -> None:
        first = self.shelf.records[self.row(SPARE)]
        loose = replace(first, id=uuid4(), body=deepcopy(first.body))
        loose.body.update(
            {"conditions_note": None, "match_scope": "exact_model", "requires_variant_confirmation": False}
        )
        self.shelf.records.insert(0, loose)
        self.shelf.codes += [replace(one, record_id=loose.id) for one in self.shelf.codes if one.record_id == first.id]
        found = await self.ask(About.FITS, part=SPARE, model="LAV-0012", **OURS, voltage="127V")
        self.assertEqual(found.state, State.CONDITIONAL)
        self.assertIn("encaixe do conector", found.text)
        self.assertLessEqual({first.id, loose.id}, set(found.records))

    async def test_no_record_is_not_a_no(self) -> None:
        found = await self.ask(About.FITS, part="12345678", model="GEL-045", **OURS)
        self.assertEqual(found.state, State.UNPROVEN)
        self.assertIn("Isso não quer dizer que não sirva", found.text)

    async def test_a_part_with_unknown_voltage_is_not_confirmed(self) -> None:
        def change(data: dict) -> None:
            (row,) = (one for one in data["catalog"]["compatibilities"] if one["part_primary_code"] == SPARE)
            row["part_voltage"] = "unknown"
            (part,) = (one for one in data["catalog"]["parts"] if one["primary_code"] == SPARE)
            part["voltage"] = "unknown"

        self.edited(change)
        found = await self.ask(About.FITS, part=SPARE, model="LAV-0012", voltage="127V", **OURS)
        self.assertEqual(found.state, State.UNPROVEN)
        self.assertIn("tensão da peça", found.text)

    async def test_swapped_codes_are_understood(self) -> None:
        found = await self.ask(About.FITS, part="LAV-0012", model=SPARE, voltage="127V", **OURS)
        self.assertEqual(found.state, State.CONDITIONAL)

    async def test_a_critical_part_warns(self) -> None:
        found = await self.ask(About.FITS, part="W-7700", **FULL)
        self.assertEqual(found.state, State.CONFIRMED)
        self.assertIn("segurança", found.warnings[0])

    async def test_the_parts_of_an_appliance(self) -> None:
        found = await self.ask(About.FITS, model="LAV-0012", **OURS)
        self.assertEqual((found.state, len(found.table["linhas"])), (State.FOUND, 4))
        some = await self.ask(About.FITS, model="LAV-0012", words="eletrobomba", voltage="220V", **OURS)
        self.assertEqual([row[0] for row in some.table["linhas"]], [PUMP_220])

    async def test_the_appliances_of_a_part(self) -> None:
        found = await self.ask(About.FITS, part=SPARE)
        self.assertEqual([row[0] for row in found.table["linhas"]], ["LAV-0012"])
        self.assertIn("encaixe", found.table["linhas"][0][3])


class CodesTests(AnswersCase):
    async def test_leading_zeros_make_another_code(self) -> None:
        found = await self.ask(About.PART, part="12345678")
        self.assertIn("Filtro ficticio", found.text)
        missing = await self.ask(About.PART, part="012345678")
        self.assertEqual(missing.state, State.UNPROVEN)
        self.assertIn("são de outros itens: 12345678, 0012345678", missing.text)

    async def test_the_code_of_another_brand_is_not_an_answer(self) -> None:
        found = await self.ask(About.PART, part=SPARE, brand="syn-beta")
        self.assertEqual(found.state, State.UNPROVEN)
        model = await self.ask(About.MODEL, model="GEL-045", brand="syn-beta")
        self.assertEqual(model.state, State.UNPROVEN)

    async def test_words_only_find_codes(self) -> None:
        found = await self.ask(About.PART, words="bomba de escoamento")
        self.assertIn("não diz o que serve", found.text)
        self.assertEqual([row[0] for row in found.table["linhas"]], [PUMP])

    async def test_a_model_shows_its_versions(self) -> None:
        found = await self.ask(About.MODEL, model="LAV-0012", **OURS)
        self.assertIn("12 kg", found.text)
        self.assertEqual({row[0] for row in found.table["linhas"]}, {"900277001", "900277002"})


class EquivalenceTests(AnswersCase):
    async def test_direction_and_condition(self) -> None:
        found = await self.ask(About.SAME, part=PUMP, **OURS)
        self.assertEqual(found.state, State.CONDITIONAL)
        self.assertIn("encaixe do conector", found.text)
        back = await self.ask(About.SAME, part=SPARE)
        self.assertEqual(back.state, State.UNPROVEN)
        self.assertIn("não o contrário", back.text)

    async def test_the_record_that_answers_wins_over_the_opposite_one(self) -> None:
        first = next(one for one in self.shelf.records if one.kind == "equivalence")
        back = replace(first, id=uuid4(), body=deepcopy(first.body))
        for ours, theirs in (("source_part_id", "target_part_id"), ("target_part_id", "source_part_id")):
            back.body[ours] = first.body[theirs]
        back.body.update({"is_conditional": False, "condition_details": None})
        self.shelf.refs[back.id] = self.shelf.refs[first.id]
        asked = {"part": SPARE, "other": PUMP, "other_brand": "syn-alfa"}
        for place in (0, len(self.shelf.records)):
            with self.subTest(place):
                self.shelf.records.insert(place, back)
                found = await self.ask(About.SAME, **asked)
                self.assertEqual(found.state, State.CONDITIONAL, found.text)
                self.assertEqual(found.records[0], first.id)
                self.shelf.records.remove(back)


class ErrorTests(AnswersCase):
    async def test_the_meaning_needs_the_brand(self) -> None:
        self.assertEqual((await self.ask(About.ERROR, error="E21")).state, State.MISSING)
        found = await self.ask(About.ERROR, error="E21", **OURS)
        self.assertEqual(found.state, State.FOUND)
        self.assertIn("não prova qual peça trocar", found.text)
        self.assertIn("tomada", found.warnings[0])
        self.assertEqual((await self.ask(About.ERROR, error="E21", brand="syn-beta")).state, State.UNPROVEN)


class HeardTests(unittest.TestCase):
    def test_voltage(self) -> None:
        for text, volts in (
            ("é 110v", "127V"), ("rede 127 volts", "127V"), ("220 V", "220V"), ("bivolt", "bivolt"),
            ("127v ou 220v", None), ("código 220-A", None), ("tenho 220", None), ("R$ 110,00", None),
        ):  # fmt: skip
            with self.subTest(text):
                self.assertEqual(hear(text).voltage, volts)
        self.assertEqual(hear("é 220", only_volts=True).voltage, "220V")
        self.assertTrue(hear("127v ou 220v").doubtful)

    def test_appliance_and_brand(self) -> None:
        heard = hear("Lava e seca da SYN-Alfa", ("syn-alfa", "syn-beta"))
        self.assertEqual((heard.category, heard.brands), ("washer_dryer", ("syn-alfa",)))
        self.assertIsNone(hear("geladeira ou fogão").category)
        self.assertEqual(hear("consultar", ("consul",)).brands, ())


if __name__ == "__main__":
    unittest.main()
