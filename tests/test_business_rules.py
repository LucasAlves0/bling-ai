"""O que uma regra de negócio aceita, como ela se aplica a uma conta e o que as rotas fazem com ela, sem banco."""

import unittest
import uuid
from datetime import UTC, date, datetime
from unittest.mock import AsyncMock, patch

from app_support import session
from bling_support import SalesOrdersTestCase, module, text_result, transition
from isolation import block_external_access
from pydantic import ValidationError

from app.access.permissions import Role
from app.business_rules import versions
from app.business_rules.policy import (
    INITIAL,
    Policy,
    Problem,
    Relative,
    RelativePeriods,
    defined_periods,
    relative_period,
    resolve,
)
from app.business_rules.versions import Draft, RulesUnreadable, RulesVersion
from app.pos.projection import Stage, stage_of

block_external_access()

ACCOUNT = [
    {"id": 9, "nome": "Atendido"},
    {"id": 6, "nome": "Em aberto"},
    {"id": 12, "nome": "Cancelado"},
    {"id": 15, "nome": "Em devolução"},
]
WHEN = datetime(2026, 12, 24, 12, tzinfo=UTC)


def policy(*included: str, **other) -> Policy:
    return Policy.model_validate({"incluidas": [{"nome": name} for name in included], **other})


def periods(zone="America/Sao_Paulo", week="segunda", end="hoje", previous="calendario") -> RelativePeriods:
    return RelativePeriods(fuso=zone, semana_comeca_em=week, vai_ate=end, anteriores=previous)


class PolicyTests(unittest.TestCase):
    def test_the_initial_rule_is_the_confirmed_one_and_invents_nothing(self):
        found = resolve(INITIAL, ACCOUNT)
        self.assertEqual((found.included, found.problems), ({9}, ()))
        self.assertEqual((INITIAL.valor, INITIAL.data, INITIAL.agrupamento), ("total", "data", "consolidado"))
        self.assertEqual((INITIAL.abertas, INITIAL.excluidas, INITIAL.periodos), ((), (), None))  # ainda sem decisão

    def test_names_are_found_whole_and_without_accents(self):
        found = resolve(policy("ATENDIDO "), [{"id": 5, "nome": "atendido"}, {"id": 6, "nome": "Atendido parcial"}])
        self.assertEqual(found.included, {5})

    def test_a_missing_or_repeated_name_is_a_problem_and_never_a_guess(self):
        found = resolve(policy("Faturado", excluidas=[{"nome": "Cancelado"}]), ACCOUNT)
        self.assertEqual([(p.nome, p.problema) for p in found.blocking], [("Faturado", Problem.MISSING)])
        twice = [*ACCOUNT, {"id": 90, "nome": "atendido"}]
        self.assertEqual(resolve(INITIAL, twice).blocking[0].problema, Problem.AMBIGUOUS)
        chosen = policy(incluidas=[{"nome": "Atendido", "id": 90}])
        self.assertEqual(resolve(chosen, twice).included, {90})
        # O mesmo ID com outro nome é outra conta, ou alguém o renomeou.
        self.assertEqual(resolve(chosen, [{"id": 90, "nome": "Outro"}]).blocking[0].problema, Problem.MISSING)

    def test_what_is_only_informative_does_not_stop_a_total(self):
        found = resolve(policy("Atendido", abertas=[{"nome": "Pendente"}]), ACCOUNT)
        self.assertEqual((len(found.problems), found.blocking), (1, ()))

    def test_out_of_the_total_is_not_the_same_as_cancelled(self):
        """D9-07: uma devolução fica fora da conta, e mesmo assim a venda aconteceu."""
        rules = policy("Atendido", excluidas=[{"nome": "Em devolução"}], canceladas=[{"nome": "Cancelado"}])
        rules = rules.model_copy(update={"abertas": policy("Em aberto").incluidas})
        stages = {status["nome"]: stage_of(str(status["id"]), rules, ACCOUNT) for status in ACCOUNT}
        self.assertEqual(
            stages,
            {
                "Atendido": Stage.FINISHED,
                "Em aberto": Stage.OPEN,
                "Cancelado": Stage.CANCELLED,
                "Em devolução": Stage.UNKNOWN,
            },
        )
        # Uma regra publicada antes desta separação continua válida, e não chama nada de cancelado.
        before = policy("Atendido", excluidas=[{"nome": "Cancelado"}])
        self.assertEqual((before.canceladas, stage_of("12", before, ACCOUNT)), ((), Stage.UNKNOWN))
        self.assertEqual(stage_of(None, rules, ACCOUNT), Stage.UNKNOWN)

    def test_invalid_rules_are_refused(self):
        for broken in (
            {"incluidas": []},
            {"incluidas": [{"nome": " "}]},
            {"incluidas": [{"nome": "Atendido"}, {"nome": "atendido"}]},
            {"incluidas": [{"nome": "Atendido"}], "excluidas": [{"nome": "ATENDIDO"}]},
            {"incluidas": [{"nome": "Atendido"}], "excluidas": [{"nome": "X"}], "canceladas": [{"nome": "x"}]},
            {"incluidas": [{"nome": "Atendido", "id": 9}], "abertas": [{"nome": "Atendido"}]},
            {"incluidas": [{"nome": "Atendido", "id": 0}]},
            {"incluidas": [{"nome": "Atendido"}], "valor": "totalProdutos"},  # sem contrato que o comprove
            {"incluidas": [{"nome": "Atendido"}], "data": "dataSaida"},
            {"incluidas": [{"nome": "Atendido"}], "agrupamento": "por_loja"},
            {"incluidas": [{"nome": "Atendido"}], "outra": 1},
            {"incluidas": [{"nome": "Atendido"}], "periodos": {"fuso": "America/Sao_Paulo"}},  # decidido pela metade
            {
                "incluidas": [{"nome": "Atendido"}],
                "periodos": {"fuso": "Brasil/Loja", "semana_comeca_em": "segunda", "vai_ate": "hoje"},
            },
        ):
            with self.subTest(broken=broken), self.assertRaises(ValidationError):
                Policy.model_validate(broken)
        both = Policy.model_validate({"incluidas": [{"nome": "Atendido", "id": 9}, {"nome": "atendido", "id": 90}]})
        self.assertEqual(len(both.incluidas), 2)

    def test_relative_periods_follow_the_zone_and_the_calendar(self):
        # 1º de janeiro em UTC ainda é 31 de dezembro na loja.
        turn = datetime(2027, 1, 1, 1, 30, tzinfo=UTC)
        for rules, wanted, now, expected in (
            (periods(), Relative.TODAY, turn, ("2026-12-31", "2026-12-31")),
            (periods("UTC"), Relative.TODAY, turn, ("2027-01-01", "2027-01-01")),
            (periods(), Relative.WEEK, turn, ("2026-12-28", "2026-12-31")),
            (periods(week="domingo", end="fim"), Relative.WEEK, turn, ("2026-12-27", "2027-01-02")),
            (periods(), Relative.MONTH, turn, ("2026-12-01", "2026-12-31")),
            (periods("UTC", end="fim"), Relative.MONTH, turn, ("2027-01-01", "2027-01-31")),
            (periods(end="fim"), Relative.MONTH, datetime(2028, 2, 10, 12, tzinfo=UTC), ("2028-02-01", "2028-02-29")),
            (periods(week="domingo"), Relative.WEEK, datetime(2026, 12, 27, 12, tzinfo=UTC), ("2026-12-27",) * 2),
            (periods(), Relative.YESTERDAY, turn, ("2026-12-30",) * 2),
            (periods("UTC"), Relative.YESTERDAY, turn, ("2026-12-31",) * 2),
            (periods(), Relative.LAST_WEEK, turn, ("2026-12-21", "2026-12-27")),
            (periods(week="domingo"), Relative.LAST_WEEK, turn, ("2026-12-20", "2026-12-26")),
            (periods(), Relative.LAST_MONTH, turn, ("2026-11-01", "2026-11-30")),
            (periods("UTC"), Relative.LAST_MONTH, turn, ("2026-12-01", "2026-12-31")),
            (periods(), Relative.LAST_MONTH, datetime(2028, 3, 31, 12, tzinfo=UTC), ("2028-02-01", "2028-02-29")),
            (periods(), Relative.YESTERDAY, datetime(2028, 3, 1, 12, tzinfo=UTC), ("2028-02-29",) * 2),
        ):
            with self.subTest(wanted=wanted, now=now, rules=rules):
                self.assertEqual(relative_period(rules, wanted, now), tuple(map(date.fromisoformat, expected)))
        with self.assertRaises(ValueError):
            relative_period(periods(), Relative.TODAY, datetime(2026, 12, 24))  # noqa: DTZ001 (é o caso testado)

    def test_what_came_before_is_offered_only_if_the_company_said_what_it_is(self):
        now = datetime(2026, 12, 24, 12, tzinfo=UTC)
        before = periods(previous=None)
        self.assertEqual(defined_periods(before), (Relative.TODAY, Relative.WEEK, Relative.MONTH))
        self.assertEqual(defined_periods(periods()), tuple(Relative))
        for wanted in (Relative.YESTERDAY, Relative.LAST_WEEK, Relative.LAST_MONTH):
            with self.subTest(wanted=wanted), self.assertRaises(ValueError):
                relative_period(before, wanted, now)
        # Uma regra publicada antes desta escolha continua válida, e nada é suposto por ela.
        old = {"fuso": "America/Sao_Paulo", "semana_comeca_em": "segunda", "vai_ate": "hoje"}
        self.assertEqual(policy("Atendido", periodos=old).periodos, before)
        self.assertIsNone(policy("Atendido").mais_vendidos_por)

    def test_a_stored_rule_that_is_not_understood_is_not_replaced(self):
        with self.assertRaises(RulesUnreadable):
            versions._policy({"incluidas": [{"nome": "Atendido"}], "de_outra_versao": True})


def sale(number: int, amount: float, status: int) -> dict:
    return {"id": number, "numero": number, "data": "2026-12-02", "total": amount, "situacao": {"id": status}}


class RulesInUseTests(SalesOrdersTestCase):
    """As regras chegam às consultas. O que é gravado está em tests/integration/test_business_rules.py."""

    DRAFT = Draft(uuid.uuid4(), policy("Atendido", "Em aberto"), WHEN, "Ana", None)
    PERIOD = {"data_inicial": "2026-12-01", "data_final": "2026-12-07"}

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.connect()
        names = [(status["id"], status["nome"]) for status in ACCOUNT]
        self.fake.results = {
            "listStatusModules": text_result({"data": [module(1, "Vendas", "Pedidos de Venda")]}),
            "listStatusModuleTransitions": text_result({"data": [transition(name, names[0]) for name in names[1:]]}),
            "listSalesOrders": text_result(
                {
                    "_meta": {"has_more": False},
                    "data": [sale(1, 10.1, 9), sale(2, 0.2, 6), sale(3, 5, 12), sale(4, 7, 15)],
                }
            ),
        }
        for name, value in (
            ("read_draft", self.DRAFT),
            ("publish", None),
            ("save_draft", None),
        ):
            changed = patch.object(versions, name, AsyncMock(return_value=value))
            setattr(self, name, changed.start())
            self.addCleanup(changed.stop)

    async def total(self) -> dict:
        answer = await self.http.get("/pedidos/vendas/total", params=self.PERIOD)
        self.assertEqual(answer.status_code, 200, answer.text)
        return answer.json()

    async def test_the_initial_rule_keeps_the_known_result_and_says_which_it_is(self):
        total = await self.total()
        self.assertEqual((total["quantidade"], total["valor"], total["pedidos_consultados"]), (1, "10.10", 4))
        self.assertEqual(total["criterios"]["situacoes"], ["Atendido"])
        self.assertEqual(total["regra"], {"versao": 0, "publicada_em": None, "substituida": False})

    async def test_one_calculation_uses_one_version_and_says_if_another_came(self):
        old = RulesVersion(policy("Atendido", "Em aberto"), 3, uuid.uuid4(), WHEN)
        new = RulesVersion(INITIAL, 4, uuid.uuid4(), WHEN)
        self.rules.side_effect = [old, new]
        total = await self.total()
        self.assertEqual((total["valor"], total["regra"]["versao"], total["regra"]["substituida"]), ("10.30", 3, True))
        self.assertEqual(total["criterios"]["situacoes"], ["Atendido", "Em aberto"])

    async def test_a_rule_that_does_not_fit_the_account_stops_the_total(self):
        self.rules.return_value = RulesVersion(policy("Faturado"), 2, uuid.uuid4(), WHEN)
        with self.assertLogs("uvicorn.error", "ERROR"):
            answer = await self.http.get("/pedidos/vendas/total", params=self.PERIOD)
        self.assertEqual(answer.status_code, 502)
        self.assertIn("“Faturado” não foi encontrada", answer.json()["detail"])
        self.assertNotIn("listSalesOrders", [call["name"] for call in self.fake.calls])

    async def test_unreadable_rules_stop_the_total(self):
        self.rules.side_effect = RulesUnreadable()
        with self.assertLogs("uvicorn.error", "ERROR"):
            answer = await self.http.get("/pedidos/vendas/total", params=self.PERIOD)
        self.assertEqual((answer.status_code, answer.json()["motivo"]), (503, "indisponivel"))

    async def simulate(self) -> dict:
        answer = await self.http.post("/regras/rascunho/simulacao", json=self.PERIOD)
        self.assertEqual(answer.status_code, 200, answer.text)
        return answer.json()

    async def test_simulation_compares_the_same_orders_once(self):
        body = await self.simulate()
        self.assertEqual((body["atual"]["valor"], body["rascunho"]["valor"]), ("10.10", "10.30"))
        self.assertIsNone(body["rascunho"]["regra"])
        uses = {status["nome"]: status["uso"] for status in body["situacoes"]}
        self.assertEqual(
            uses,
            {"Atendido": "entra", "Em aberto": "entra", "Cancelado": "nao_citada", "Em devolução": "nao_citada"},
        )
        self.assertEqual([call["name"] for call in self.fake.calls].count("listSalesOrders"), 1)

    async def test_simulation_shows_what_does_not_fit(self):
        self.read_draft.return_value = Draft(
            uuid.uuid4(),
            policy("Faturado", excluidas=[{"nome": "Cancelado"}], abertas=[{"nome": "Em aberto"}]),
            WHEN,
            "Ana",
            None,
        )
        body = await self.simulate()
        self.assertEqual(body["problemas"], [{"nome": "Faturado", "problema": "ausente"}])
        self.assertEqual((body["rascunho"], body["atual"]["valor"]), (None, "10.10"))
        self.assertEqual(
            [status["uso"] for status in body["situacoes"]], ["aberta", "nao_citada", "fora", "nao_citada"]
        )
        self.rules.return_value = RulesVersion(policy("Outra"), 1, uuid.uuid4(), WHEN)
        self.fake.calls.clear()
        self.assertEqual((await self.simulate())["atual"], None)
        self.assertNotIn("listSalesOrders", [call["name"] for call in self.fake.calls])
        wrong = {"data_inicial": "2026-12-07", "data_final": "2026-12-01"}
        self.assertEqual((await self.http.post("/regras/rascunho/simulacao", json=wrong)).status_code, 422)

    async def publish_draft(self):
        body = {"id": str(self.DRAFT.id), "versao": WHEN.isoformat(), "ativa": None}
        return await self.http.post("/regras/rascunho/publicacao", json=body)

    async def test_only_a_rule_that_fits_the_account_is_published(self):
        answer = await self.publish_draft()
        self.assertEqual(answer.status_code, 200, answer.text)
        self.publish.assert_awaited_once()
        self.publish.reset_mock()
        self.read_draft.return_value = Draft(self.DRAFT.id, policy("Faturado"), WHEN, "Ana", None)
        answer = await self.publish_draft()
        self.assertEqual((answer.status_code, answer.json()["motivo"]), (422, "corrigir"))
        self.assertIn("“Faturado” não existe na conta", answer.json()["detail"])
        self.publish.assert_not_awaited()

    async def test_without_a_connection_nothing_is_published(self):
        await self.http.post("/auth/bling/disconnect")
        answer = await self.publish_draft()
        self.assertEqual(answer.status_code, 409)
        self.assertIn("Conecte ao Bling", answer.json()["detail"])
        self.publish.assert_not_awaited()

    async def test_only_the_owner_changes_the_rules(self):
        body = {"versao": None, "regra": INITIAL.model_dump(mode="json")}
        for role, status in ((Role.OWNER, 200), (Role.ADMIN, 403), (Role.MANAGER, 403), (Role.SELLER, 403)):
            self.reading.return_value = session(role=role)
            with self.subTest(role=role):
                self.assertEqual((await self.http.post("/regras/rascunho", json=body)).status_code, status)
        self.save_draft.assert_awaited_once()
        self.reading.return_value = session(minutes=60)  # publicar pede a senha recente
        self.assertEqual((await self.publish_draft()).json()["motivo"], "confirmar_senha")


if __name__ == "__main__":
    unittest.main()
