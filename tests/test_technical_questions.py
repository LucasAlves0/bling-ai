"""O que uma mensagem pergunta à base técnica: nada do que o modelo propõe vale sem estar nela."""

import unittest

from app.assistant.context import Lookup
from app.assistant.context import read as reread
from app.assistant.technical import TECHNICAL, Proposed, asks, criteria, kept, may_ask, understood
from app.knowledge.answers import About, Asked, State, Waits, answer
from app.products.source import SearchBy
from tests.knowledge_shelf import MemoryShelf, published

BRANDS = ("syn-alfa", "syn-beta", "syn-reposicao")
FITS = About.FITS


def read(message, proposed, earlier=None, confirmed=()):
    return understood(message, proposed, earlier, BRANDS, confirmed)


class SaidTests(unittest.TestCase):
    def test_a_code_that_nobody_wrote_is_refused(self):
        message = "A peça 0012345678 serve na LAV-0012?"
        self.assertIsNotNone(read(message, Proposed(FITS, "0012345678", model="LAV-0012")).asked)
        for wrong in (
            Proposed(FITS, "12345678", model="LAV-0012"),  # sem os zeros é outra peça
            Proposed(FITS, "0012345678", model="LAV-0013"),
            Proposed(FITS, "0012345678", model="LAV-0012", label="900277001"),
            Proposed(About.ERROR, error="E21"),
            Proposed(About.PART, words="placa"),
        ):
            with self.subTest(wrong):
                self.assertIsNone(read(message, wrong).asked)

    def test_a_value_confirmed_in_a_photo_counts_as_said(self):
        found = read(
            "Essa peça serve?", Proposed(FITS, "0012345678", model="LAV-0012"), None, ("0012345678", "lav 0012")
        )
        self.assertEqual(found.asked.model, "LAV-0012")

    def test_the_application_reads_label_revision_voltage_and_brand(self):
        found = read(
            "A 0012345678 serve na LAV-0012 da Syn Alfa, PNC 900 277 001 rev. 02, 110V?",
            Proposed(FITS, "0012345678", model="LAV-0012", brand="Syn Beta"),
        ).asked
        self.assertEqual(
            (found.label, found.revision, found.voltage, found.brand), ("900277001", "02", "127V", "syn-alfa")
        )

    def test_the_voltage_of_the_part_is_not_the_one_of_the_appliance(self):
        proposed = Proposed(FITS, "0012345678", model="LAV-0012")
        self.assertIsNone(read("A bomba 0012345678 127V serve na LAV-0012?", proposed).asked.voltage)
        self.assertEqual(read("A bomba 0012345678 serve na LAV-0012 127V?", proposed).asked.voltage, "127V")

    def test_two_voltages_are_not_chosen(self):
        proposed = Proposed(FITS, "0012345678", model="LAV-0012")
        self.assertIsNone(read("A 0012345678 serve na LAV-0012, 127V ou 220V?", proposed).asked)

    def test_a_brand_belongs_to_the_code_before_it(self):
        found = read(
            "A 0012345678 da Syn Beta serve na LAV-0012 da Syn Alfa?", Proposed(FITS, "0012345678", model="LAV-0012")
        ).asked
        self.assertEqual((found.part_brand, found.brand), ("syn-beta", "syn-alfa"))

    def test_a_brand_the_base_does_not_have_is_not_ignored(self):
        found = read("A AFT-900 serve na LAV-0012 da Brastemp?", Proposed(FITS, "AFT-900", model="LAV-0012")).asked
        self.assertEqual(found.brand, "brastemp")

    def test_the_verb_of_the_person_wins(self):
        self.assertIs(read("AFT-900 serve na LAV-0012?", Proposed(About.PART, "AFT-900")).asked.about, FITS)
        self.assertIs(read("O que substitui a AFT-900?", Proposed(About.PART, "AFT-900")).asked.about, About.SAME)

    def test_a_code_left_out_is_told(self):
        found = read("A AFT-900 e a 0012345679 servem na LAV-0012?", Proposed(FITS, "AFT-900", model="LAV-0012"))
        self.assertIn("0012345679", found.warnings[0])

    def test_what_is_a_technical_question(self):
        for text in ("a peça X12 serve na Y?", "qual o equivalente da 001?", "erro E21 na lavadora"):
            self.assertTrue(asks(text), text)
        for text in ("para que serve um capacitor?", "tem a peça 0012345678?", "total de ontem"):
            self.assertFalse(asks(text), text)
        self.assertTrue(may_ask("quais peças da LAV-0012?"))


class ContinuesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        data = published()
        data["catalog"]["parts"].pop(3)
        self.shelf = MemoryShelf(data)

    async def say(self, message, proposed, earlier=None):
        found = read(message, proposed, earlier)
        self.assertIsNotNone(found.asked)
        got = await answer(self.shelf, found.asked)
        lookup = Lookup(TECHNICAL, waits=got.waits, technical=kept(found.asked))
        self.assertEqual(reread(lookup.stored()), lookup)  # o que é guardado volta igual
        return got, lookup, found

    async def test_each_answer_brings_only_what_was_missing(self):
        got, before, _ = await self.say(
            "A 0012345678 serve na LAV-0012?", Proposed(FITS, "0012345678", model="LAV-0012")
        )
        self.assertEqual(got.waits, Waits.BRAND)
        got, before, _ = await self.say("Syn Alfa", Proposed(FITS), before)
        self.assertEqual(got.waits, Waits.LABEL)
        got, before, _ = await self.say("900277001", Proposed(FITS, code="900277001"), before)
        self.assertIn("revisão", got.text)
        got, before, _ = await self.say("02", Proposed(FITS), before)
        self.assertEqual(got.state, State.CONFIRMED)
        got, _, found = await self.say("e com 220v?", Proposed(FITS), before)
        self.assertEqual(got.state, State.UNPROVEN)
        self.assertIn("etiqueta", found.reused)

    async def test_the_brand_of_the_part_can_be_answered(self):
        self.shelf = MemoryShelf()
        proposed = Proposed(FITS, "0012345678", model="LAV-0012")
        got, before, _ = await self.say(
            "A 0012345678 serve na LAV-0012 da Syn Alfa, PNC 900277001 versão 02?", proposed
        )
        self.assertEqual(got.waits, Waits.PART_BRAND)
        got, _, _ = await self.say("Syn Alfa", Proposed(FITS), before)
        self.assertEqual(got.state, State.CONFIRMED)

    async def test_another_appliance_does_not_inherit_the_label(self):
        whole = Asked(FITS, "0012345678", None, "LAV-0012", "syn-alfa", None, "900277001", "02", "127V")
        before = Lookup(TECHNICAL, technical=kept(whole))
        found = read("e na GEL-045?", Proposed(FITS, model="GEL-045"), before).asked
        self.assertEqual((found.part, found.label, found.voltage), ("0012345678", None, None))

    def test_a_product_lookup_lends_its_code(self):
        before = Lookup("procurar_produto", by=SearchBy.CODE, text="AFT-900")
        self.assertEqual(read("e serve na LAV-0012?", Proposed(FITS, model="LAV-0012"), before).asked.part, "AFT-900")

    def test_a_changed_page_cannot_store_anything_else(self):
        for wrong in ({"assunto": "x" * 61}, {"outro": "x"}, {"peca": 1}, []):
            self.assertIsNone(reread({"ferramenta": TECHNICAL, "tecnica": wrong}))
        self.assertIsNone(
            understood(
                "e na LAV-0012?", Proposed(FITS), Lookup(TECHNICAL, technical=(("assunto", "x"),)), ()
            ).asked.part
        )

    def test_what_was_used_is_shown(self):
        shown = dict(criteria(Asked(FITS, "0012345678", None, "LAV-0012", "syn-alfa", None, None, None, "127V")))
        self.assertEqual(shown, {"Peça": "0012345678", "Modelo": "LAV-0012", "Marca": "Syn Alfa", "Tensão": "127 V"})


if __name__ == "__main__":
    unittest.main()
