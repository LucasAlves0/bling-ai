"""As recomendações aprendidas de ponta a ponta: análise no worker, decisão, publicação, uso no caixa e volta atrás.

Tudo de verdade menos o Bling e as vendas passadas, que são inventadas: nenhuma fonte real foi comprovada (DT-49).
"""

import asyncio
import json
import unittest
import uuid
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import psycopg
from access_support import BRUNO, DAVI, HUGO, identity
from app_support import app
from learning_support import ACCEPT, END, LEARNING, START, LearningTestCase, habit, pair_of, sold
from session_support import ANA, FABIO, A, B
from sqlalchemy import text
from store_support import OTHER, X, Y, order
from support import eventually
from test_links import DEPOSITO, NORTE
from test_session_routes import Browser

from app.access.context import company_transaction
from app.access.links import PlaceKind
from app.access.team import TeamChanged
from app.config import ApiDatabase, WorkerDatabase
from app.database.errors import DatabaseFailure
from app.learning import curation
from app.learning.history import Coverage, HistoryPage
from app.learning.learner import STALE_SECONDS, learning_chores
from app.offers.settings import Mode

RULES = "/sugestoes/regras"


class AnalysisTests(LearningTestCase):
    async def test_the_counts_are_the_ones_made_by_hand(self):
        tab = await self.page(ANA)
        found = await self.learned(tab)
        run, pair = found["analise"], pair_of(found)
        self.assertEqual((run["estado"], run["simulada"], run["regra"], run["unidade"]), ("done", True, 1, None))
        self.assertEqual((run["inicio"], run["fim"]), (START.isoformat(), END.isoformat()))
        facts = run["resumo"]
        self.assertEqual((facts["pedidos"], facts["cestas"], facts["cestas_depois"]), (360, 270, 90))
        self.assertEqual({one["produto_x"]["id"] for one in found["pares"]}, {X, Y})  # os dois sentidos, e só eles
        self.assertEqual(
            pair["descoberta"],
            {"cestas": 270, "com_x": 90, "com_y": 45, "juntos": 45, "suporte": 0.1667, "confianca": 0.5,
             "popularidade": 0.1667, "lift": 3.0},
        )  # fmt: skip
        later = pair["depois"]
        self.assertEqual([later[name] for name in ("cestas", "com_x", "com_y", "juntos")], [90, 30, 15, 15])
        self.assertEqual((pair["decisao"], pair["regra_manual"]), (None, False))
        self.assertEqual((self.valid(), self.trail(1)), ([], [("learning.requested", "succeeded", True)]))

    async def test_only_counts_are_kept(self):
        """Nenhum pedido, dia de venda ou cesta fica no banco."""
        await self.learned(await self.page(ANA))
        columns = self.query(
            "SELECT DISTINCT column_name::text FROM information_schema.columns WHERE table_name = 'learning_pairs'"
        )
        self.assertFalse({name for (name,) in columns} & {"order", "order_ref", "day", "customer", "seller", "store"})
        stored = self.value("SELECT facts::text FROM learning_runs")
        self.assertNotIn('"a0"', stored)
        self.assertEqual(self.value("SELECT count(*) FROM learning_pairs"), 2)

    async def test_history_in_another_order_and_in_other_pages_gives_the_same_pairs(self):
        tab = await self.page(ANA)
        first = await self.learned(tab)
        self.history.known, self.history.page_size = habit()[::-1], 7
        second = await self.learned(tab)
        shown = [[{**one, "id": None} for one in found["pares"]] for found in (first, second)]
        self.assertEqual(*shown)

    async def test_a_doubtful_history_teaches_nothing(self):
        tab, whole = await self.page(ANA), habit()
        late = Coverage(START + timedelta(days=1), END, True)
        same = replace(whole[0], status=12)
        for reason, known, covers in (
            ("historico_incompleto", whole, late),
            ("historico_incompleto", whole, Coverage(START, END, False)),
            ("historico_mudou", (*whole, same), None),
            ("historico_incerto", (*whole, *(sold(f"c{day}", day, X, status=77) for day in range(60))), None),
            ("poucas_vendas", whole[:190], None),
        ):
            with self.subTest(reason=reason):
                self.history.known, self.history.covers = known, covers or Coverage(START, END, True)
                await self.ok(await tab.post(f"{LEARNING}/analises", unidade=None))
                self.assertEqual(await self.learner.work(), reason)
                found = await self.newest(tab)
                self.assertEqual((found["analise"]["estado"], found["analise"]["motivo"]), ("refused", reason))
                self.assertEqual((found["pares"], found["analise"]["resumo"]), ([], None))

    async def test_a_source_that_never_ends_is_refused(self):
        tab = await self.page(ANA)

        async def nothing(*_):
            return HistoryPage((), more=True)

        with patch.object(self.history, "orders", nothing):
            await self.ok(await tab.post(f"{LEARNING}/analises", unidade=None))
            self.assertEqual(await self.learner.work(), "historico_incompleto")

    async def test_one_unit_counts_only_its_own_stores(self):
        tab = await self.page(ANA)
        answer = await tab.post(f"{LEARNING}/analises", unidade=str(DEPOSITO))
        self.assertEqual((answer.status_code, "não tem uma loja" in answer.json()["detail"]), (422, True))
        await self.store("101", DEPOSITO)
        await self.store("102", NORTE)
        # Na Norte o hábito é outro, e os números dela não podem aparecer nos do Depósito.
        others = tuple(replace(one, order=f"n-{one.order}") for one in habit("102"))
        self.history.known = (*habit(), *others)
        found = await self.learned(tab, DEPOSITO)
        self.assertEqual(
            (found["analise"]["unidade"]["nome"], found["analise"]["resumo"]["pedidos"]), ("Depósito", 360)
        )
        self.assertEqual(pair_of(found)["descoberta"]["cestas"], 270)
        self.history.separates_stores = False
        answer = await tab.post(f"{LEARNING}/analises", unidade=str(DEPOSITO))
        self.assertEqual((answer.status_code, "de que loja" in answer.json()["detail"]), (422, True))

    async def test_what_changes_during_the_reading_wins(self):
        """A conexão, a regra da empresa, a loja da unidade e o acesso de quem pediu, trocados com a leitura no meio."""
        self.query("UPDATE company_memberships SET can_curate = true WHERE user_id = %s AND company_id = %s", HUGO, A)
        link = await self.store("101", DEPOSITO)

        async def another_account():
            self.accounts[A] = 8
            await self.connect(A)

        async def another_rule():
            self.publish_rules(A, ANA)

        async def another_store():
            self.query("UPDATE bling_store_links SET ended_at = now(), end_reason = 'removed' WHERE id = %s", link)

        async def no_longer_curates():
            self.query("UPDATE company_memberships SET can_curate = false WHERE user_id = %s", HUGO)

        for reason, change in (
            ("regra_mudou", another_rule),
            ("unidade_mudou", another_store),
            ("acesso_encerrado", no_longer_curates),
            ("conexao_mudou", another_account),
        ):
            with self.subTest(reason=reason):
                tab = await self.page(HUGO if change is no_longer_curates else ANA)
                unit = str(DEPOSITO) if change is another_store else None
                await self.ok(await tab.post(f"{LEARNING}/analises", unidade=unit))
                read = self.history.orders

                async def changing(*asked, read=read, change=change):
                    page = await read(*asked)
                    await change()
                    return page

                with patch.object(self.history, "orders", changing):
                    self.assertEqual(await self.learner.work(), reason)
                self.assertEqual(self.value("SELECT count(*) FROM learning_pairs"), 0)

    async def test_one_at_a_time_and_a_lost_worker_does_not_hold_it(self):
        tab = await self.page(ANA)
        await self.ok(await tab.post(f"{LEARNING}/analises", unidade=None))
        answer = await tab.post(f"{LEARNING}/analises", unidade=None)
        self.assertEqual((answer.status_code, "em andamento" in answer.json()["detail"]), (422, True))
        claim = "SELECT run, attempt FROM claim_learning_run(%s)"
        with psycopg.connect(**self.settings(WorkerDatabase).connection("perdido")) as lost:
            run, attempt = lost.execute(claim, [STALE_SECONDS]).fetchone()
            self.assertIsNone(await self.learner.work())  # outro já a pegou, e ainda não confirmou
        self.assertEqual(attempt, 1)
        self.assertIsNone(await self.learner.work())  # confirmou, e está dentro do prazo
        self.query("UPDATE learning_runs SET claimed_at = now() - interval '1 day'")
        self.assertEqual(await self.learner.work(), "feita")
        # O perdido volta: o resultado dele já não é o de ninguém.
        with psycopg.connect(**self.settings(WorkerDatabase).connection("perdido")) as lost:
            finish = "SELECT finish_learning_run(%s, 1, 'leitura_falhou', NULL, NULL, NULL, NULL)"
            self.assertEqual(lost.execute(finish, [run]).fetchone(), ("perdida",))
        self.assertEqual(self.query("SELECT state, attempts FROM learning_runs"), [("done", 2)])

    async def test_it_gives_up_after_three_lost_workers(self):
        tab = await self.page(ANA)
        await self.ok(await tab.post(f"{LEARNING}/analises", unidade=None))
        self.query("UPDATE learning_runs SET state = 'running', attempts = 3, claimed_at = now() - interval '1 day'")
        self.assertIsNone(await self.learner.work())
        self.assertEqual(self.query("SELECT state, reason FROM learning_runs"), [("refused", "leitura_falhou")])

    async def test_two_workers_never_do_the_same_one(self):
        for person, company in ((ANA, A), (DAVI, B)):
            await self.ok(await (await self.page(person, company)).post(f"{LEARNING}/analises", unidade=None))
        first, second = await asyncio.gather(self.learner.work(), self.new_learner().work())
        self.assertIn("feita", (first, second))
        while await self.learner.work():
            pass
        self.assertEqual(
            self.query("SELECT company_id, state, attempts FROM learning_runs ORDER BY id"),
            [(A, "done", 1), (B, "done", 1)],
        )

    async def test_a_company_does_not_ask_forever(self):
        tab = await self.page(ANA)
        self.history.covers = Coverage(START, END, False)
        for _ in range(20):
            await self.ok(await tab.post(f"{LEARNING}/analises", unidade=None))
            await self.learner.work()
        answer = await tab.post(f"{LEARNING}/analises", unidade=None)
        self.assertEqual((answer.status_code, "20 análises" in answer.json()["detail"]), (422, True))

    async def test_a_refusal_stays_while_a_publication_could_bring_the_pair_back(self):
        tab = await self.page(ANA)
        current = await self.in_force(tab)
        await self.ok(await tab.post(f"{LEARNING}/publicacao/reversao", vista=current["id"]))
        await self.ok(await self.decide(tab, pair_of(await self.learned(tab)), aceito=False, motivo="Não serve."))
        self.query("UPDATE learning_runs SET finished_at = finished_at - interval '91 days'")
        [forget] = learning_chores(self.learner, on=False)
        await forget.do(self.open(WorkerDatabase))
        answer = await tab.post(f"{LEARNING}/publicacao/restauracao", publicacao=current["id"], vista=None)
        self.assertEqual((answer.status_code, self.valid()), (422, []))
        self.assertEqual(self.value("SELECT count(*) FROM learning_runs"), 2)

    async def test_a_decision_made_during_the_cleanup_is_kept(self):
        tab = await self.page(ANA)
        pair = pair_of(await self.learned(tab))
        self.query("UPDATE learning_runs SET finished_at = finished_at - interval '91 days'")
        [forget] = learning_chores(self.learner, on=False)
        database = self.open(WorkerDatabase)
        async with company_transaction(self.database, identity(ANA)) as operation:
            asked = text("SELECT review_learning_pair(:pair, 0, CAST(:content AS jsonb))")
            content = json.dumps({"decisao": "rejected", "motivo": "Não serve.", "compatibilidade": "unknown",
                                  "estoque_minimo": "1", "prioridade": 50})  # fmt: skip
            await operation.session.execute(asked, {"pair": pair["id"], "content": content})
            cleaning = asyncio.create_task(forget.do(database))  # escolheu a análise, e espera por esta transação
            await eventually(self.waiting)
        with self.assertRaises(DatabaseFailure):
            await cleaning
        await forget.do(database)
        self.assertEqual(self.value("SELECT count(*) FROM learning_reviews"), 1)

    async def test_old_counts_go_and_the_ones_behind_a_rule_stay(self):
        tab = await self.page(ANA)
        await self.in_force(tab)
        await self.learned(tab)
        self.query("UPDATE learning_runs SET finished_at = finished_at - interval '91 days'")
        [forget] = learning_chores(self.learner, on=False)  # a limpeza não depende do recurso ligado
        await forget.do(self.open(WorkerDatabase))
        self.assertEqual(self.value("SELECT count(*) FROM learning_runs"), 1)
        self.assertEqual(self.value("SELECT count(*) FROM learning_rules"), 1)


class CurationTests(LearningTestCase):
    async def test_nothing_enters_by_itself(self):
        tab = await self.page(ANA)
        found = await self.learned(tab)
        answer = await self.publish(tab)
        self.assertEqual(answer.status_code, 409)
        # Aceito sem a compatibilidade confirmada também não vai: associação não diz que a peça serve.
        await self.ok(await self.decide(tab, pair_of(found), compatibilidade="unknown", evidencia=None))
        self.assertEqual((await self.publish(tab)).status_code, 409)
        self.assertEqual(self.valid(), [])

    async def test_a_decision_needs_its_reasons(self):
        tab = await self.page(ANA)
        pair = pair_of(await self.learned(tab))
        for changes in (
            {"titulo": None},
            {"compatibilidade": "incompatible"},
            {"evidencia": "  "},
            {"aceito": False, "motivo": None},
        ):
            with self.subTest(changes=changes):
                self.assertEqual((await self.decide(tab, pair, **changes)).status_code, 422)
        self.assertEqual(self.value("SELECT count(*) FROM learning_reviews"), 0)

    async def test_decisions_are_added_and_never_changed(self):
        tab = await self.page(ANA)
        pair = pair_of(await self.learned(tab))
        await self.ok(await self.decide(tab, pair))
        self.assertEqual((await self.decide(tab, pair)).status_code, 409)  # a tela ainda mostrava nenhuma
        await self.ok(await self.decide(tab, pair, vista=1, aceito=False, motivo="Não serve no modelo novo."))
        shown = pair_of(await self.newest(tab))["decisao"]
        self.assertEqual((shown["numero"], shown["aceito"], shown["por"]), (2, False, "Ana Exemplo"))
        self.assertEqual(self.query("SELECT number, decision FROM learning_reviews ORDER BY number"),
                         [(1, "accepted"), (2, "rejected")])  # fmt: skip
        with self.assertRaises(psycopg.errors.RestrictViolation):
            self.query("UPDATE learning_reviews SET decision = 'accepted' WHERE number = 2")
        self.assertEqual((await self.publish(tab)).status_code, 409)

    async def test_published_reverted_and_restored(self):
        tab = await self.page(ANA)
        current = await self.in_force(tab)
        self.assertEqual((current["numero"], current["regras"], current["terminou_em"]), (1, 1, None))
        self.assertEqual(self.valid(), [(X, Y, "Bomba com retentor")])
        [rule] = (await tab.get(RULES)).json()["regras"]
        self.assertEqual((rule["aprendida"], rule["publicada"]["evidencia"]), (True, ACCEPT["evidencia"]))
        await self.ok(await tab.post(f"{LEARNING}/publicacao/reversao", vista=current["id"]))
        self.assertEqual((self.valid(), (await self.status(tab))["em_vigor"]), ([], None))
        self.assertEqual((await tab.post(f"{LEARNING}/publicacao/reversao", vista=current["id"])).status_code, 409)
        await self.ok(await tab.post(f"{LEARNING}/publicacao/restauracao", publicacao=current["id"], vista=None))
        again = (await self.status(tab))["em_vigor"]
        self.assertEqual((again["numero"], again["restaura"]), (2, current["id"]))
        self.assertEqual(self.valid(), [(X, Y, "Bomba com retentor")])
        self.assertEqual(
            [action for action, outcome, _ in self.trail(6) if outcome == "succeeded"],
            [f"learning.{name}" for name in ("requested", "reviewed", "published", "reverted", "published")],
        )

    async def test_what_was_rejected_later_does_not_come_back_with_an_old_publication(self):
        tab = await self.page(ANA)
        current = await self.in_force(tab)
        await self.ok(await tab.post(f"{LEARNING}/publicacao/reversao", vista=current["id"]))
        pair = pair_of(await self.newest(tab))
        await self.ok(await self.decide(tab, pair, vista=1, aceito=False, motivo="Devolvida duas vezes."))
        answer = await tab.post(f"{LEARNING}/publicacao/restauracao", publicacao=current["id"], vista=None)
        self.assertEqual((answer.status_code, "decisão mais nova" in answer.json()["detail"]), (422, True))
        self.assertEqual(self.valid(), [])

    async def test_the_newest_word_on_the_two_products_wins_even_from_another_analysis(self):
        tab = await self.page(ANA)
        current = await self.in_force(tab)
        first = await self.newest(tab)
        await self.ok(await tab.post(f"{LEARNING}/publicacao/reversao", vista=current["id"]))
        second = pair_of(await self.learned(tab))
        for changes in (
            {"compatibilidade": "unknown", "evidencia": None},  # a confirmação foi retirada
            {"vista": 1, "aceito": False, "motivo": "Devolvida duas vezes."},
        ):
            await self.ok(await self.decide(tab, second, **changes))
            for answer in (
                await tab.post(f"{LEARNING}/publicacao/restauracao", publicacao=current["id"], vista=None),
                await self.publish(tab, None, first),
            ):
                with self.subTest(changes=changes, path=answer.url.path):
                    self.assertEqual((answer.status_code, "outra análise" in answer.json()["detail"]), (422, True))
        self.assertEqual(self.valid(), [])
        await self.ok(await self.decide(tab, second, vista=2))
        await self.ok(await tab.post(f"{LEARNING}/publicacao/restauracao", publicacao=current["id"], vista=None))
        self.assertEqual(len(self.valid()), 1)

    async def test_a_decision_changed_while_the_bling_answers_stops_the_publication(self):
        for changes in ({"compatibilidade": "unknown", "evidencia": None}, {"titulo": "Outro título"}):
            with self.subTest(changes=changes):
                tab = await self.page(ANA)
                pair = pair_of(await self.learned(tab))
                await self.ok(await self.decide(tab, pair))

                async def correct(_: str, tab=tab, pair=pair, changes=changes) -> None:
                    self.products.after = None
                    await self.ok(await self.decide(tab, pair, vista=1, **changes))

                self.products.after = correct
                self.assertEqual((await self.publish(tab)).status_code, 409)
                self.assertEqual(self.valid(), [])

    async def two_analyses(self, tab: Browser, **changes) -> tuple[dict, dict]:
        """O mesmo par aceito em uma análise e, depois, em outra, com o que mudou. Devolve as duas."""
        first = await self.learned(tab)
        await self.ok(await self.decide(tab, pair_of(first)))
        first = await self.newest(tab)
        second = await self.learned(tab)
        await self.ok(await self.decide(tab, pair_of(second), **changes))
        return first, await self.newest(tab)

    async def test_an_approval_that_another_one_replaced_is_not_published(self):
        """REV-220-01: aprovar de novo o par, em outra análise e com outros limites, supera a aprovação anterior."""
        for changes in (
            {"evidencia": "Conferido de novo, só no modelo atual."},
            {"prioridade": 80},
            {"estoque_minimo": "3"},
        ):
            with self.subTest(changes=changes):
                tab = await self.page(ANA)
                first, _ = await self.two_analyses(tab, **changes)
                answer = await self.publish(tab, None, first)
                self.assertEqual((answer.status_code, self.valid()), (422, []), answer.text)
                self.assertIn("decisão mais nova", answer.json()["detail"])

    async def test_the_decision_in_force_is_the_one_published_and_restoring_stays_explicit(self):
        tab = await self.page(ANA)
        first = await self.learned(tab)
        await self.ok(await self.decide(tab, pair_of(first)))
        await self.ok(await self.publish(tab))
        former = (await self.status(tab))["em_vigor"]
        await self.ok(await self.decide(tab, pair_of(await self.learned(tab)), titulo="Outro título", prioridade=80))
        await self.ok(await self.publish(tab, former["id"]))
        stored = "SELECT title, priority FROM offer_rule_versions WHERE published_at IS NOT NULL AND ended_at IS NULL"
        self.assertEqual(self.query(stored), [("Outro título", 80)])
        current = (await self.status(tab))["em_vigor"]
        # Voltar a uma publicação é pedir, pelo nome dela, as decisões daquela época.
        asked = {"publicacao": former["id"], "vista": current["id"]}
        await self.ok(await tab.post(f"{LEARNING}/publicacao/restauracao", **asked))
        self.assertEqual(self.query(stored), [("Bomba com retentor", 50)])

    async def test_deciding_again_in_the_older_analysis_makes_it_the_decision_in_force(self):
        tab = await self.page(ANA)
        first, _ = await self.two_analyses(tab, prioridade=80)
        await self.ok(await self.decide(tab, pair_of(first), vista=1, titulo="Escolha final"))
        run = first["analise"]["id"]
        await self.ok(await self.publish(tab, None, (await tab.get(f"{LEARNING}/analises/{run}")).json()))
        self.assertEqual(self.valid(), [(X, Y, "Escolha final")])

    async def test_an_approval_replaced_while_the_bling_answers_publishes_nothing(self):
        """Aqui a conferência da aplicação já passou: quem recusa é o banco, e a publicação anterior fica inteira."""
        tab = await self.page(ANA)
        current = await self.in_force(tab)
        await self.ok(await self.decide(tab, pair_of(await self.newest(tab), Y), titulo="Retentor com bomba"))
        first = await self.newest(tab)
        second = pair_of(await self.learned(tab), Y)

        async def approve_elsewhere(_: str) -> None:
            self.products.after = None
            await self.ok(await self.decide(tab, second, titulo="Retentor com bomba", prioridade=80))

        self.products.after = approve_elsewhere
        self.assertEqual((await self.publish(tab, current["id"], first)).status_code, 409)
        self.assertEqual(self.valid(), [(X, Y, "Bomba com retentor")])
        self.assertEqual((await self.status(tab))["em_vigor"]["id"], current["id"])
        self.assertEqual(self.value("SELECT count(*) FROM learning_publications"), 1)

    async def test_the_database_restores_only_what_the_former_publication_had(self):
        """Dizer que é uma restauração não abre caminho para uma decisão que aquela publicação não levou."""
        tab = await self.page(ANA)
        first, second = await self.two_analyses(tab, prioridade=80)
        await self.ok(await self.publish(tab, None, second))
        published = (await self.status(tab))["em_vigor"]["id"]
        await self.ok(await tab.post(f"{LEARNING}/publicacao/reversao", vista=published))
        stale = first["pares"][[one["produto_x"]["id"] for one in first["pares"]].index(X)]["decisao"]
        restored = await curation.read_former(self.database, identity(ANA), uuid.UUID(published))
        review = SimpleNamespace(
            id=uuid.UUID(stale["id"]), title=stale["titulo"], compatibility=stale["compatibilidade"],
            evidence=stale["evidencia"], min_stock=Decimal(1), priority=stale["prioridade"],
        )  # fmt: skip
        forged = replace(restored, chosen=(curation.Chosen(review, restored.chosen[0].pair),))
        products = {one.id: one for one in self.products.products}
        with self.assertRaises(TeamChanged):
            await curation.publish(self.database, identity(ANA), None, forged, products)
        self.assertEqual(self.valid(), [])

    async def test_a_decision_made_during_a_publication_waits_for_it(self):
        tab, other = await self.page(ANA), await self.page(ANA)
        first = await self.learned(tab)
        await self.ok(await self.decide(tab, pair_of(first)))
        first = await self.newest(tab)
        second = pair_of(await self.learned(tab))
        writing, go, add = asyncio.Event(), asyncio.Event(), curation._add

        async def held(*asked) -> None:
            await add(*asked)
            writing.set()
            await go.wait()

        with patch.object(curation, "_add", held):
            publishing = asyncio.create_task(self.publish(tab, None, first))
            await writing.wait()
            deciding = asyncio.create_task(self.decide(other, second, prioridade=80))
            await eventually(self.waiting)
            self.assertFalse(deciding.done())
            go.set()
            await self.ok(await publishing)
            await self.ok(await deciding)
        self.assertEqual(self.valid(), [(X, Y, "Bomba com retentor")])

    async def test_a_newer_approval_elsewhere_in_another_scope_changes_nothing(self):
        """Outra unidade e outra empresa decidem por si: a aprovação da empresa toda continua sendo a vigente."""
        await self.store("101", DEPOSITO)
        tab = await self.page(ANA)
        first = await self.learned(tab)
        await self.ok(await self.decide(tab, pair_of(first)))
        first = await self.newest(tab)
        await self.ok(await self.decide(tab, pair_of(await self.learned(tab, DEPOSITO)), prioridade=80))
        davi = await self.page(DAVI, B)
        await self.ok(await self.decide(davi, pair_of(await self.learned(davi)), prioridade=80))
        await self.ok(await self.publish(tab, None, first))
        self.assertEqual(self.valid(), [(X, Y, "Bomba com retentor")])

    async def silenced(self, path: str, **more) -> None:
        """Alguém cala a regra na lista de regras. A publicação seguinte e a volta à anterior não a trazem falando."""
        tab = await self.page(ANA)
        current = await self.in_force(tab)
        self.assertEqual((current["regras"], current["valendo"]), (1, 1))
        [rule] = (await tab.get(RULES)).json()["regras"]
        await self.ok(await tab.post(f"{RULES}/{rule['id']}/{path}", revisao=rule["revisao"], **more))
        current = (await self.status(tab))["em_vigor"]
        self.assertEqual((current["regras"], current["valendo"]), (1, 0))
        await self.ok(await self.decide(tab, pair_of(await self.newest(tab), Y), titulo="Retentor com bomba"))
        await self.ok(await self.publish(tab, current["id"]))
        listed = {"Bomba com retentor": True, "Retentor com bomba": False}

        async def paused() -> dict[str, bool]:
            return {one["publicada"]["titulo"]: one["pausada"] for one in (await tab.get(RULES)).json()["regras"]}

        self.assertEqual(await paused(), listed)
        current = (await self.status(tab))["em_vigor"]
        self.assertEqual((current["regras"], current["valendo"]), (2, 1))
        # Tirar de vigor leva também a que estava pausada, e voltar a esta não a solta.
        await self.ok(await tab.post(f"{LEARNING}/publicacao/reversao", vista=current["id"]))
        self.assertEqual((self.valid(), await paused()), ([], {}))
        await self.ok(await tab.post(f"{LEARNING}/publicacao/restauracao", publicacao=current["id"], vista=None))
        self.assertEqual(await paused(), listed)

    async def test_a_rule_someone_paused_stays_paused_in_the_next_publication(self):
        await self.silenced("pausa", pausada=True)

    async def test_a_rule_someone_archived_comes_back_paused(self):
        await self.silenced("arquivamento")

    async def test_a_new_publication_replaces_the_former_at_once(self):
        tab = await self.page(ANA)
        current = await self.in_force(tab)
        found = await self.newest(tab)
        await self.ok(await self.decide(tab, pair_of(found), vista=1, titulo="Outro título"))
        await self.ok(await self.decide(tab, pair_of(found, Y), titulo="Retentor com bomba"))
        self.assertEqual((await self.publish(tab, None)).status_code, 409)  # a tela não mostrava a que vale
        await self.ok(await self.publish(tab, current["id"]))
        self.assertEqual(sorted(self.valid()), [(X, Y, "Outro título"), (Y, X, "Retentor com bomba")])
        self.assertEqual(len((await self.status(tab))["publicacoes"]), 2)

    async def test_a_rule_written_by_hand_is_never_replaced(self):
        """O segundo par repete uma regra manual: a publicação inteira é desfeita, e a anterior continua valendo."""
        tab = await self.page(ANA)
        current = await self.in_force(tab)
        await self.rule(trigger=self.products.products[-2], offer=self.products.products[-3], title="À mão")
        before = self.valid()
        found = await self.newest(tab)
        self.assertTrue(pair_of(found, Y)["regra_manual"])
        await self.ok(await self.decide(tab, pair_of(found, Y)))
        answer = await self.publish(tab, current["id"])
        self.assertEqual((answer.status_code, "escrita à mão" in answer.json()["detail"]), (422, True))
        self.assertEqual((self.valid(), (await self.status(tab))["em_vigor"]["id"]), (before, current["id"]))
        await self.ok(await tab.post(f"{LEARNING}/publicacao/reversao", vista=current["id"]))
        self.assertEqual(self.valid(), [(Y, X, "À mão")])

    async def test_a_learned_rule_changes_only_by_another_publication(self):
        tab = await self.page(ANA)
        await self.in_force(tab)
        [rule] = (await tab.get(RULES)).json()["regras"]
        draft = {"titulo": "Trocada", "produto_x": X, "produto_y": OTHER}
        answer = await tab.post(RULES, **draft, regra=rule["id"], revisao=rule["revisao"])
        self.assertEqual((answer.status_code, "análise das vendas" in answer.json()["detail"]), (422, True))
        # Pausar uma só continua sendo o jeito mais rápido de calar uma sugestão ruim.
        await self.ok(await tab.post(f"{RULES}/{rule['id']}/pausa", revisao=rule["revisao"], pausada=True))
        self.assertEqual(self.valid(), [(X, Y, "Bomba com retentor")])

    async def test_a_product_that_left_the_catalogue_stops_everything(self):
        tab = await self.page(ANA)
        await self.ok(await self.decide(tab, pair_of(await self.learned(tab))))
        gone = self.products.products.pop(-2)
        answer = await self.publish(tab)
        self.assertEqual((answer.status_code, "não foi encontrado" in answer.json()["detail"]), (422, True))
        self.products.products.append(replace(gone, active=False))
        self.assertEqual((await self.publish(tab)).status_code, 422)
        self.assertEqual((self.valid(), self.value("SELECT count(*) FROM learning_publications")), ([], 0))

    async def test_products_of_the_former_account_are_not_published(self):
        tab = await self.page(ANA)
        current = await self.in_force(tab)
        await self.ok(await tab.post(f"{LEARNING}/publicacao/reversao", vista=current["id"]))
        self.accounts[A] = 8
        await self.connect(A)
        tab = await self.page(ANA)
        found = await self.newest(tab)
        self.assertFalse(found["analise"]["conexao_atual"])
        self.assertEqual((await self.status(tab))["publicacoes"][0]["valendo"], 0)
        for answer in (
            await self.publish(tab, None, found),
            await tab.post(f"{LEARNING}/publicacao/restauracao", publicacao=current["id"], vista=None),
        ):
            self.assertEqual((answer.status_code, "conectou de novo" in answer.json()["detail"]), (422, True))
        self.assertEqual(self.valid(), [])

    async def test_what_counts_as_working_follows_the_account_and_not_the_connection(self):
        """Uma conexão nova que prova ser da mesma conta mantém as regras: a tela diz o mesmo que a avaliação."""
        tab = await self.page(ANA)
        await self.in_force(tab)
        self.query("ALTER TABLE offer_rule_versions DISABLE TRIGGER USER")
        self.query("UPDATE offer_rule_versions SET account_id = 'conta-1', generation = 999")
        self.query("ALTER TABLE offer_rule_versions ENABLE TRIGGER USER")
        for account, working in (("conta-1", 1), ("conta-2", 0)):
            with self.subTest(account=account):
                self.query("UPDATE bling_connections SET account_id = %s", account)
                self.assertEqual((await self.status(tab))["em_vigor"]["valendo"], working)

    async def test_two_people_publishing_at_once_leave_one_publication(self):
        tab, other = await self.page(ANA), await self.page(ANA)
        await self.ok(await self.decide(tab, pair_of(await self.learned(tab))))
        found = await self.newest(tab)
        answers = await asyncio.gather(self.publish(tab, None, found), self.publish(other, None, found))
        self.assertEqual(sorted(one.status_code for one in answers), [200, 409])
        self.assertEqual((len(self.valid()), self.value("SELECT count(*) FROM learning_publications")), (1, 1))

    async def test_whoever_loses_the_curation_while_the_bling_answers_publishes_nothing(self):
        self.query("UPDATE company_memberships SET can_curate = true WHERE user_id = %s AND company_id = %s", HUGO, A)
        tab = await self.page(HUGO)
        await self.ok(await self.decide(tab, pair_of(await self.learned(tab))))
        found = await self.newest(tab)

        async def leave(_: str) -> None:
            self.query("UPDATE company_memberships SET can_curate = false WHERE user_id = %s", HUGO)

        self.products.after = leave
        self.assertEqual((await self.publish(tab, None, found)).status_code, 403)
        self.assertEqual(self.valid(), [])


class ReachTests(LearningTestCase):
    async def test_only_curators_of_the_same_company(self):
        tab = await self.page(ANA)
        current = await self.in_force(tab)
        found = await self.newest(tab)
        run, pair = found["analise"]["id"], pair_of(found)
        for person in (HUGO, BRUNO, FABIO):
            with self.subTest(person=person):
                theirs = await self.page(person)
                self.assertEqual((await theirs.get(LEARNING)).status_code, 403)
                self.assertEqual((await theirs.get(f"{LEARNING}/analises/{run}")).status_code, 403)
                self.assertEqual((await self.decide(theirs, pair, vista=1)).status_code, 403)
                answer = await theirs.post(f"{LEARNING}/publicacao/reversao", vista=current["id"])
                self.assertEqual(answer.status_code, 403)
        # O proprietário da outra empresa não vê que ela existe, e não a muda nem sabendo o código.
        davi = await self.page(DAVI, B)
        self.assertEqual((await self.status(davi))["analises"], [])
        self.assertEqual((await davi.get(f"{LEARNING}/analises/{run}")).status_code, 404)
        self.assertEqual((await self.decide(davi, pair, vista=1)).status_code, 409)
        self.assertEqual((await self.publish(davi, None, found)).status_code, 409)
        self.assertEqual((await davi.post(f"{LEARNING}/publicacao/reversao", vista=current["id"])).status_code, 409)
        restore = await davi.post(f"{LEARNING}/publicacao/restauracao", publicacao=current["id"], vista=None)
        self.assertEqual(restore.status_code, 409)
        self.assertEqual(self.valid(), [(X, Y, "Bomba com retentor")])

    async def test_the_database_refuses_whoever_goes_around_the_routes(self):
        tab = await self.page(ANA)
        await self.in_force(tab)
        tables = "learning_runs", "learning_pairs", "learning_reviews", "learning_publications", "learning_rules"
        context = "SELECT set_config('app.user_id', %s, true), set_config('app.company_id', %s, true)"
        for person, company in ((HUGO, A), (FABIO, A), (DAVI, B)):
            with psycopg.connect(**self.settings(ApiDatabase).connection("por fora")) as session:
                session.execute(context, [str(person), str(company)])
                for table in tables:
                    found = session.execute(f"SELECT count(*) FROM {table}").fetchone()  # noqa: S608
                    self.assertEqual(found, (0,), (person, table))
                if person != DAVI:
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                        session.execute("SELECT open_learning_publication(NULL)")


class SellingTests(LearningTestCase):
    async def ready(self):
        await self.store("101", DEPOSITO)
        await self.store("10", DEPOSITO, kind=PlaceKind.DEPOSIT)
        self.stocked("10")
        await self.turn(Mode.LIVE)
        await self.seat(FABIO, DEPOSITO, 7, 101)

    async def sell(self, number: int, *, learned: bool) -> int:
        """Quantas sugestões existem depois desta venda, com a chave do servidor ligada ou não."""
        self.fake.put(7, order(number, 7, 101, X))
        self.assertEqual(await self.tell(number, f"ev-{number}"), 204)
        await self.work(self.selling(learned=learned))
        return len(self.offered())

    async def test_it_reaches_the_counter_only_with_the_switch_on_and_stops_when_reverted(self):
        await self.ready()
        tab = await self.page(ANA)
        current = await self.in_force(tab)
        self.assertEqual(await self.sell(1, learned=False), 0)  # publicada, e o servidor não a usa
        self.assertEqual(await self.sell(2, learned=True), 1)
        await self.ok(await tab.post(f"{LEARNING}/publicacao/reversao", vista=current["id"]))
        self.assertEqual(await self.sell(3, learned=True), 1)

    async def test_the_rules_written_by_hand_work_either_way(self):
        await self.ready()
        await self.rule()
        self.assertEqual(await self.sell(1, learned=False), 1)
        self.assertEqual(await self.sell(2, learned=True), 2)


class SwitchTests(LearningTestCase):
    async def test_off_still_reads_and_reverts_and_nothing_else(self):
        tab = await self.page(ANA)
        current = await self.in_force(tab)
        found = await self.newest(tab)
        with patch.object(app.state, "pos", self.settings_of(learned=False)):
            shown = await self.status(tab)
            self.assertEqual(
                (shown["ligado"], bool(shown["motivo"]), shown["em_vigor"]["id"]), (False, True, current["id"])
            )
            for answer in (
                await tab.post(f"{LEARNING}/analises", unidade=None),
                await self.decide(tab, pair_of(found), vista=1),
                await self.publish(tab, current["id"], found),
                await tab.post(f"{LEARNING}/publicacao/restauracao", publicacao=current["id"], vista=None),
                await tab.get(f"{LEARNING}/experimento"),
            ):
                self.assertEqual((answer.status_code, "desligadas" in answer.json()["detail"]), (409, True))
            sale = {"itens": [{"produto": X}], "unidade": str(DEPOSITO), "estoque": {Y: "5"}}
            self.assertEqual((await tab.post(f"{RULES}/simulacao", **sale)).json()["avaliadas"], [])
            # Com algo em vigor, a página ainda mostra a área: é por ela que se reverte.
            listed = (await tab.get(RULES)).json()
            self.assertEqual((listed["aprendizado"], [one["ignorada"] for one in listed["regras"]]), (True, [True]))
            await self.ok(await tab.post(f"{LEARNING}/publicacao/reversao", vista=current["id"]))
        self.assertEqual(self.valid(), [])

    async def test_without_a_source_there_is_nothing_to_ask(self):
        tab = await self.page(ANA)
        with patch.object(app.state, "history_source", None):
            self.assertIn("Ainda não há vendas passadas", (await self.status(tab))["motivo"])
            self.assertEqual((await tab.post(f"{LEARNING}/analises", unidade=None)).status_code, 409)
        await self.ok(await tab.post(f"{LEARNING}/analises", unidade=None))
        self.assertEqual(await self.new_learner(None).work(), "sem_fonte")

    async def test_the_rehearsal_says_it_is_one(self):
        shown = (await (await self.page(ANA)).get(f"{LEARNING}/experimento")).json()
        self.assertEqual((shown["simulado"], shown["margem"], shown["resultado"]), (True, None, "mais_compras"))
        self.assertAlmostEqual(shown["efeito_real"], 0.06 * 0.8 * 0.95)
        self.assertLess(shown["minimo"], shown["efeito_real"])
        self.assertGreater(shown["maximo"], shown["efeito_real"])

    async def test_an_unknown_analysis(self):
        tab = await self.page(ANA)
        self.assertEqual((await tab.get(f"{LEARNING}/analises/{uuid.uuid4()}")).status_code, 404)


if __name__ == "__main__":
    unittest.main()
