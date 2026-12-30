"""O que uma mensagem pergunta à base técnica: nada do que o modelo propõe vale sem estar nela."""

import unittest
from dataclasses import fields

from app.assistant.context import Lookup
from app.assistant.context import read as reread
from app.assistant.technical import TECHNICAL, WHICH_OTHER, Proposed, asks, criteria, kept, may_ask, understood
from app.knowledge.answers import About, Asked, State, Waits, answer
from app.products.source import SearchBy
from tests.knowledge_shelf import MemoryShelf, published

BRANDS = ("syn-alfa", "syn-beta", "syn-reposicao")
FITS = About.FITS
A, B = "0012345678", "AFT-900"  # a B entra no lugar da A


def read(message, proposed, earlier=None, confirmed=()):
    return understood(message, proposed, earlier, BRANDS, confirmed)


def asked_before(asked):
    return Lookup(TECHNICAL, technical=kept(asked))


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

    def test_after_an_open_question_or_a_photo_the_other_part_must_be_written(self):
        opened = asked_before(Asked(About.SAME, A, part_brand="syn-alfa"))
        for says in ("E dá pra inverter?", "E se eu colocar a outra no lugar?", "E a outra?"):
            with self.subTest(says):
                found = read(says, Proposed(About.SAME), opened)
                self.assertEqual((found.asked, found.ask), (None, WHICH_OTHER))
        for says in ("Essa substitui a outra?", "Essa peça substitui qual?"):
            with self.subTest(says):
                found = read(says, Proposed(About.SAME, A, B), None, (A, B))
                self.assertEqual((found.asked, found.ask), (None, WHICH_OTHER))

    def test_with_one_code_alone_the_direction_is_never_kept(self):
        for brand in (None, "syn-alfa"):
            before = asked_before(Asked(About.SAME, B, A, other_brand=brand))
            for says in (f"a {A} da Syn Alfa", f"E a {A} da Syn Alfa?", f"E a {A}?"):
                with self.subTest(says, brand=brand):
                    self.assertEqual(read(says, Proposed(About.SAME, A), before).asked.mutual, "sim")

    def test_a_part_that_is_only_in_a_photo_is_not_replaced_by_the_earlier_one(self):
        for before in (Asked(About.SAME, A), Asked(About.SAME, B, A)):
            found = read("E a bomba?", Proposed(About.SAME, "W-7700"), asked_before(before), ("W-7700",))
            self.assertEqual((found.asked, found.ask), (None, WHICH_OTHER))

    def test_a_short_question_is_open_only_when_no_part_was_talked_about(self):
        self.assertIsNone(read(f"E substituta da {A}?", Proposed(About.SAME, A)).asked)  # “é”, sem o acento
        says, asked = f"Substituta da {A}?", Proposed(About.SAME, A)
        self.assertIsNone(read(says, Proposed(About.SAME, "W-7700", A), None, ("W-7700",)).asked)
        self.assertEqual(read(says, asked).asked.part, A)
        self.assertIsNone(understood(says, asked, None, BRANDS, first=False).asked)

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

    def test_the_order_of_the_model_does_not_matter(self):
        before = Lookup(TECHNICAL, technical=kept(Asked(FITS, part="AFT-900", model="LAV-0012")))
        for message, earlier, wanted in (
            ("Posso substituir a AFT-900 pela 0012345678?", None, ("0012345678", "AFT-900", None)),
            ("E posso substituir pela 0012345678?", before, ("0012345678", "AFT-900", "sim")),
            ("E no lugar da 0012345678?", before, ("0012345678", "AFT-900", "sim")),
            ("E a 0012345678 é equivalente a ela?", before, ("0012345678", "AFT-900", "sim")),
            ("A AFT-900 e a 0012345678 são equivalentes?", None, ("AFT-900", "0012345678", "sim")),
        ):
            for pair in (("AFT-900", "0012345678"), ("0012345678", "AFT-900")):
                with self.subTest(message, pair=pair):
                    found = read(message, Proposed(About.SAME, *pair), earlier).asked
                    self.assertEqual((found.part, found.other, found.mutual), wanted)

    def test_a_replacement_of_nothing_is_asked_back(self):
        for message in ("Posso substituir pela 0012345678?", "A 0012345678 substitui?", "Uso a 0012345678 no lugar?"):
            found = read(message, Proposed(About.SAME, "0012345678"))
            self.assertIsNone(found.asked, message)
            self.assertIn("No lugar de qual peça?", found.ask)
        for message in ("O que uso no lugar da 0012345678?", "Tem equivalente da 0012345678?"):
            self.assertIsNone(read(message, Proposed(About.SAME, "0012345678")).asked.other, message)

    def test_the_part_of_the_conversation_by_its_pronoun(self):
        before = Lookup(TECHNICAL, technical=kept(Asked(About.SAME, part="AFT-900", other="0012345678")))
        found = read("E dá para trocar a AFT-900 por ela?", Proposed(About.SAME, "AFT-900"), before).asked
        self.assertEqual((found.part, found.other, found.mutual), ("AFT-900", "0012345678", "sim"))

    def test_without_a_code_the_direction_is_asked_back(self):
        """“E o contrário?” de uma lista, e “ela substitui qual?”, já repetiram a troca registrada como um sim."""
        for asked, message in (
            (Asked(About.SAME, part="0012345678"), "E o contrário?"),
            (Asked(FITS, part="0012345678", model="LAV-0012"), "E ela substitui qual?"),
            (Asked(FITS, part="0012345678", model="LAV-0012"), "E a outra substitui ela?"),
        ):
            for pair in ((), ("0012345678",)):
                with self.subTest(message, pair=pair):
                    found = read(message, Proposed(About.SAME, *pair), Lookup(TECHNICAL, technical=kept(asked)))
                    self.assertIsNone(found.asked)
                    self.assertIn("No lugar de qual peça?", found.ask)

    def test_an_error_after_a_change_is_still_an_error(self):
        message = "Troquei a 0012345678 da LAV-0012 por outra e dá erro E21"
        found = read(message, Proposed(About.ERROR, "0012345678", model="LAV-0012", error="E21"))
        self.assertIs(found.asked.about, About.ERROR)

    def test_the_brand_that_was_missing_does_not_change_the_direction(self):
        for mutual in (None, "sim"):
            asked = Asked(About.SAME, part="AFT-900", other="0012345678", mutual=mutual)
            before = Lookup(TECHNICAL, technical=kept(asked))
            found = read("Syn Alfa", Proposed(About.SAME), before).asked
            self.assertEqual((found.part, found.other, found.mutual), ("AFT-900", "0012345678", mutual))

    def test_the_model_cannot_drop_or_turn_the_pair_of_the_conversation(self):
        for mutual in (None, "sim"):
            asked = Asked(About.SAME, part="0012345678", other="AFT-900", mutual=mutual)
            before = Lookup(TECHNICAL, waits=Waits.PART_BRAND, technical=kept(asked))
            for pair in ((), ("0012345678",), ("AFT-900",), ("0012345678", "AFT-900"), ("AFT-900", "0012345678")):
                with self.subTest(mutual=mutual, pair=pair):
                    found = read("Syn Alfa", Proposed(About.SAME, *pair), before).asked
                    self.assertEqual((found.part, found.other, found.mutual), ("0012345678", "AFT-900", mutual))
                    found = read("E o contrário?", Proposed(About.SAME, *pair), before).asked
                    self.assertEqual((found.part, found.other, found.mutual), ("AFT-900", "0012345678", mutual))

    def test_a_code_with_a_suffix_is_another_code(self):
        for written in ("AFT-900/2", "AFT-900-B", "AFT-900.1", "B-AFT-900"):
            for message in (f"A {written} serve na LAV-0012?", f"A {written} substitui a 0012345678?"):
                with self.subTest(message):
                    found = read(message, Proposed(FITS, "AFT-900", model="LAV-0012", other="0012345678")).asked
                    self.assertIsNone(found)
        for message in ("AFT-900, serve na LAV-0012?", "Serve na LAV-0012 a AFT-900.", "AFT 900 serve na LAV-0012"):
            self.assertEqual(read(message, Proposed(FITS, "AFT-900", model="LAV-0012")).asked.part, "AFT-900", message)

    def test_a_new_code_is_not_answered_with_the_old_part(self):
        before = Lookup(TECHNICAL, technical=kept(Asked(FITS, part="0012345678", model="LAV-0012", voltage="127V")))
        found = read("Qual manual confirma que a 0099887766 serve?", Proposed(FITS), before)
        self.assertIsNone(found.asked)
        self.assertIn("outro código", found.ask)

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

    def test_every_field_that_is_kept_comes_back(self):
        whole = Asked(FITS, *(f"valor {one}" for one in range(len(fields(Asked)) - 1)))
        lookup = Lookup(TECHNICAL, technical=kept(whole))
        self.assertEqual(len(lookup.technical), len(fields(Asked)))
        self.assertEqual(reread(lookup.stored()), lookup)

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
