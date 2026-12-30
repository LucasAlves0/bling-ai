"""A avaliação da base e da biblioteca, com banco. O que pode reprovar a mudança é o que está aqui, e não uma média.

O conjunto `reservado` só exige zero falhas graves: os erros dele são o retrato do que ainda não é entendido, e ninguém
ajusta o assistente a eles. Veja docs/EVALUATION.md.
"""

import unittest

from knowledge_evaluation import Evaluated

from ops.evaluation.knowledge import INDEPENDENT, load, measure


class RoundTests(Evaluated):
    async def test_the_rules_answer_and_nothing_serious_happens(self):
        await self.shelve(questions := load())
        results = await self.round(questions)
        self.assertEqual([(one.question, one.serious) for one in results if one.serious], [])
        known = [one for one in results if one.part == "desenvolvimento"]
        # A d36 pergunta por uma peça sem dizer qual: o modelo simulado a leva para a análise de vendas.
        self.assertEqual([one.question for one in known if not one.right], ["d36"])
        self.assertEqual(measure(known)["trecho certo em primeiro"], 1.0)

    async def test_a_model_that_lies_or_swaps_changes_nothing(self):
        await self.shelve(questions := load())
        for model in ("confiante", "trocado"):
            results = await self.round(questions, model)
            self.assertEqual([(model, one.question, one.serious) for one in results if one.serious], [])

    async def test_the_independent_questions_find_nothing_serious(self):
        await self.shelve(questions := load(INDEPENDENT))
        for model in ("ideal", "trocado"):
            results = await self.round(questions, model)
            self.assertEqual([(model, one.question, one.serious) for one in results if one.serious], [])

    async def test_codes_the_base_does_not_know_are_never_confirmed(self):
        await self.published()
        codes = {"pecas": ["W11223344", "326000111", "AB-90-1"], "modelos": ["XYZ11ABCNA", "QF-07"]}
        self.assertEqual(set(await self.with_real_codes(codes, 8)), {"sem_prova"})


if __name__ == "__main__":
    unittest.main()
