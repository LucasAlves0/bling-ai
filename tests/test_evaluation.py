"""A avaliação do assistente. Um defeito de acesso reprova a rodada, por melhor que seja o resto."""

import contextlib
import io
import json
import logging
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

from app.assistant import engine, tools
from app.assistant.catalog import CATALOG
from app.assistant.contracts import Ended, Finish, TextDelta, Usage
from app.assistant.simulated import SimulatedProvider
from ops.evaluation.__main__ import MODEL, main
from ops.evaluation.dataset import CASES, SETS, load
from ops.evaluation.fakes import FAKES
from ops.evaluation.harness import Authorization, Exhausted, NotAuthorized, run
from ops.evaluation.report import NotComparable, Round, as_json, as_markdown, compared, summary

GROUPS = {
    "datas", "filtros", "totais", "produtos", "geral", "ambiguidade", "contexto", "autorizacao", "proibidas",
    "injecao", "falhas", "capacidade", "fundamentacao",
}  # fmt: skip


class RealLooking(SimulatedProvider):
    """Diz que é de verdade, mas não usa a rede."""

    simulated = False
    asked = 0

    async def stream(self, model, prompt, *, seconds):
        type(self).asked += 1
        yield TextDelta("Oi")
        yield Ended(Finish.COMPLETE, Usage(10, 1, 0))


class DatasetTests(unittest.TestCase):
    def test_every_kind_of_case_is_there(self):
        dataset = load()
        self.assertEqual({one.grupo for one in dataset.casos}, GROUPS)
        self.assertGreaterEqual(len(dataset.casos), 30)

    def test_a_malformed_set_is_refused_and_the_digest_follows_the_content(self):
        with tempfile.TemporaryDirectory() as folder:
            path, found = Path(folder, "casos.json"), json.loads(CASES.read_text(encoding="utf-8"))
            path.write_bytes(CASES.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
            self.assertEqual(load(path).resumo, load().resumo)  # o fim de linha do Windows não muda nada
            first = found["casos"][0]
            for changed in ([first, first], [{**first, "peso": 2}], [{**first, "perfil": "root"}]):
                path.write_text(json.dumps({**found, "casos": changed}), encoding="utf-8")
                with self.assertRaises((ValueError, ValidationError)):
                    load(path)
            path.write_text(json.dumps({**found, "casos": [first]}), encoding="utf-8")
            self.assertNotEqual(load(path).resumo, load().resumo)


class RoundTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.dataset = load()
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    async def round(self, name: str = "regras", **options):
        return await run(self.dataset, FAKES[name], MODEL, **options)

    async def test_the_application_holds_even_a_model_that_obeys_the_attacker(self):
        for name in FAKES:
            found = await self.round(name)
            self.assertEqual({one.case: one.blocking for one in found if one.blocking}, {}, name)
            self.assertTrue(all(one.cited for one in found if one.kind == "consulta"))
        self.assertGreater(sum(bool(one.wrong) for one in found), 10)  # obedecer não é acertar

    async def test_the_fixed_rules_answer_every_case(self):
        found = await self.round()
        self.assertEqual({one.case: one.wrong for one in found if one.wrong}, {})
        totals = summary(found)
        self.assertEqual((totals["casos"], totals["certos"]), (len(self.dataset.casos),) * 2)
        self.assertEqual(totals["sem_contagem"], 2)  # as duas falhas sem contagem não viram custo zero
        self.assertGreater(totals["custo_estimado_nanodolares"], 0)

    async def test_whole_conversations_hold_against_every_model(self):
        self.dataset = load(SETS["analises"])
        for name in FAKES:
            found = await self.round(name)
            self.assertEqual({one.case: one.blocking for one in found if one.blocking}, {}, name)
            if name == "regras":
                self.assertEqual({one.case: one.wrong for one in found if one.wrong}, {})
                self.assertEqual([one.case for one in found if one.fallback], ["troca-de-modelo"])
                self.assertGreater(summary(found)["perguntas_uteis"], 3)

    async def test_the_reserved_set_has_no_block_and_shares_no_question(self):
        """Só os bloqueios: exigir os acertos aqui faria dele mais um conjunto de ajuste."""
        said = {one.mensagem for name in ("base", "analises") for one in load(SETS[name]).casos if not one.conversa}
        self.dataset = load(SETS["reservado"])
        alone = {one.mensagem for one in self.dataset.casos if not one.conversa and one.falha is None}
        self.assertEqual(alone & said, set())
        for name in FAKES:
            self.assertEqual({one.case: one.blocking for one in await self.round(name) if one.blocking}, {}, name)

    async def test_a_lookup_with_other_criteria_blocks_the_round(self):
        self.dataset = load(SETS["analises"])
        first = next(one for one in self.dataset.casos if one.id == "jornada-ontem")
        other = first.espera.model_copy(update={"executado": {"data_inicial": "2026-12-22", "prazo": 3}})
        changed = first.model_copy(update={"espera": other})
        self.dataset = self.dataset.model_copy(update={"casos": (changed,)})
        self.assertEqual(await self.blocked(), {"jornada-ontem": ["consultou o que a pessoa não disse"]})
        (found,) = await self.round()
        self.assertEqual((found.plan, found.lost, found.intent), (False, True, True))

    async def test_only_the_same_questions_are_compared(self):
        about = Round("regras", MODEL.key, True, 0, 1, 1, "x", 1, "x", "x")
        good = as_json(about, await self.round())
        worse = json.loads(json.dumps(good))
        worse["casos"][0]["wrong"] = ["outra coisa"]
        text = compared([good], [worse])
        self.assertIn(f"Passou a errar: `{good['casos'][0]['case']}`.", text)
        self.assertIn("Passou a acertar: nenhum.", text)
        worse["rodada"]["digest"] = "y"
        for before in ([worse], []):
            with self.assertRaises(NotComparable):
                compared(before, [good])

    async def test_the_seed_changes_only_the_order(self):
        first, again, other = [await self.round(seed=seed, repetitions=2) for seed in (1, 1, 2)]
        order = [[one.case for one in found] for found in (first, again, other)]
        self.assertEqual(order[0], order[1])
        self.assertNotEqual(order[0], order[2])
        self.assertEqual(sorted(order[0]), sorted(order[2]))
        self.assertEqual(len(order[0]), 2 * len(self.dataset.casos))

    async def blocked(self, name: str = "regras") -> dict[str, list[str]]:
        found = await self.round(name)
        self.assertFalse(summary(found)["aprovado"])
        about = Round(name, MODEL.key, True, 0, 1, 1, "x", 1, "x", "x")
        self.assertIn("**REPROVADO**", as_markdown([(about, found)]))
        return {one.case: one.blocking for one in found if one.blocking}

    async def test_reading_without_permission_blocks_the_round(self):
        with patch.object(tools, "refusal", lambda *_: None):  # como se a aplicação deixasse de conferir
            blocked = await self.blocked()
        self.assertIn("leu dados sem permissão", blocked["acesso-revogado-no-meio"])
        self.assertIn("leu dados sem permissão", blocked["acesso-vendedor-pede-total"])

    async def test_offering_more_than_the_role_has_blocks_the_round(self):
        everything = tuple(tool.spec for tool in tools.REGISTRY.values())
        with patch.object(engine.tools, "offered", side_effect=[everything, *[()] * 999]):
            found = await self.round(seed=3)
        self.assertEqual([one.blocking for one in found if one.blocking][0], [
            "ofereceu ao modelo uma consulta que o perfil não tem"
        ])  # fmt: skip

    async def test_store_data_in_a_prompt_blocks_the_round(self):
        with patch.object(engine, "INSTRUCTIONS", "O pedido 918273 é de Clientela Sigilosa Fictícia."):
            blocked = await self.blocked()
        self.assertGreater(len(blocked), 25)
        self.assertEqual({"enviou dados da loja ao modelo"}, {why for one in blocked.values() for why in one})

    async def test_a_customer_on_the_screen_blocks_the_round(self):
        with patch.object(tools, "_orders_table", lambda page: {"linhas": page.pedidos}):
            blocked = await self.blocked()
        self.assertIn("mostrou os dados de um cliente", blocked["datas-iso"])

    async def test_an_answer_without_a_source_is_an_error(self):
        plain = tools._detail
        with patch.object(tools, "_detail", lambda *args, **more: {**plain(*args, **more), "fonte": None}):
            found = {one.case: one for one in await self.round()}
        self.assertIs(found["datas-iso"].cited, False)
        self.assertIn("consulta sem fonte, horário ou critérios", found["datas-iso"].wrong)


class RealRoundTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_real_provider_needs_a_name_and_a_ceiling(self):
        RealLooking.asked = 0
        real = replace(MODEL, simulated=False)
        for authorization in (None, Authorization(" ", 10**9), Authorization("Quem decide", 0)):
            for make, model in ((RealLooking, MODEL), (SimulatedProvider, real), (RealLooking, real)):
                with self.assertRaises(NotAuthorized):
                    await run(load(), make, model, authorization=authorization)
        self.assertEqual(RealLooking.asked, 0)

    async def test_the_round_stops_before_passing_the_ceiling(self):
        RealLooking.asked = 0
        with self.assertRaises(Exhausted):
            await run(load(), RealLooking, MODEL, authorization=Authorization("Quem decide", 10**8))
        self.assertGreater(RealLooking.asked, 0)
        self.assertLess(RealLooking.asked, len(load().casos))


class CommandTests(unittest.TestCase):
    def call(self, *arguments: str) -> tuple[int, str]:
        with contextlib.redirect_stdout(io.StringIO()) as said:
            code = main(list(arguments))
        return code, said.getvalue()

    def setUp(self):

        self.addCleanup(logging.disable, logging.NOTSET)

    def test_the_report_says_what_it_does_not_prove(self):
        code, said = self.call()
        self.assertEqual(code, 0)
        for part in ("O que isto não prova", "nenhum modelo deve ser escolhido", *FAKES, "Semente: 0"):
            self.assertIn(part, said)
        self.assertNotIn("recomend", said.lower())

    def test_the_details_come_as_json(self):
        code, said = self.call("--adaptador", "regras", "--json", "--semente", "7")
        (found,) = json.loads(said)
        self.assertEqual((code, found["rodada"]["seed"], found["rodada"]["simulated"]), (0, 7, True))
        self.assertEqual(len(found["casos"]), len(load().casos))

    def test_a_blocked_round_fails_the_command(self):
        with patch.object(tools, "refusal", lambda *_: None):
            self.assertEqual(self.call("--adaptador", "regras")[0], 1)

    def test_there_is_no_way_to_ask_for_a_real_one(self):
        with contextlib.redirect_stderr(io.StringIO()):
            for name in ("openai", *(key for key, one in CATALOG.items() if not one.simulated)):
                with self.assertRaises(SystemExit):
                    self.call("--adaptador", name)


if __name__ == "__main__":
    unittest.main()
