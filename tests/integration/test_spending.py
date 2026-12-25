"""O painel de uso, com o banco real: o que se estima, o que se reserva e o que ninguém sabe ficam separados."""

import asyncio
import unittest
from datetime import timedelta
from decimal import Decimal

from access_support import DAVI, HUGO, identity
from session_support import ANA, FABIO, A, B, approve
from sqlalchemy import text
from test_ai_budget import KNOWN, BudgetTestCase

from app.database.errors import DatabaseFailure
from app.insights.spending import read_spending

USAGE = "/painel/uso"


class SpendingTests(BudgetTestCase):
    async def usage(self, tab=None, days=30) -> dict:
        answer = await (tab or self.ana).get(f"{USAGE}?dias={days}")
        self.assertEqual(answer.status_code, 200, answer.text)
        return answer.json()

    async def test_unknown_is_not_zero(self):
        approve(self, A)
        view = await self.usage()
        self.assertEqual((view["total"]["estimado"], view["total"]["natureza"]), (None, "inconclusivo"))
        await self.spend(1000)  # sem contagem no fim
        view = await self.usage()
        total = view["total"]
        self.assertEqual((total["chamadas"], total["sem_contagem"], total["estimado"]), (1, 1, None))
        self.assertEqual((Decimal(total["reservado"]), total["natureza"]), (Decimal("0.000001"), "incompleto"))
        await self.spend(1000, usage=KNOWN)
        await self.spend(1000, free=True)
        total = (await self.usage())["total"]
        self.assertEqual((total["chamadas"], total["sem_contagem"], total["recusadas"]), (2, 1, 1))
        self.assertGreater(Decimal(total["estimado"]), 0)

    async def test_every_division_has_the_same_sum(self):
        approve(self, A)
        for who in (None, identity(FABIO)):
            await self.spend(1000, who=who, usage=KNOWN)
        view = await self.usage()
        for part in ("por_provedor", "por_modelo", "por_recurso", "por_pessoa"):
            with self.subTest(part=part):
                self.assertEqual(sum(one["chamadas"] for one in view[part]), 2)
                self.assertEqual(
                    sum(Decimal(one["estimado"]) for one in view[part]), Decimal(view["total"]["estimado"])
                )
        self.assertEqual(len(view["por_pessoa"]), 2)
        self.assertEqual([one["nome"] for one in view["por_recurso"]], ["Conversas"])
        # Um preço de teste nunca parece uma cobrança, e o que não se sabe é dito.
        self.assertTrue(view["so_simuladas"] and view["tabelas"][0]["simulada"])
        self.assertEqual(view["moeda"], "USD")
        self.assertIn("Custo por mil sugestões", view["sem_dados"])
        self.query("UPDATE ai_usage SET price_version = 'antiga', simulated = false")
        view = await self.usage()
        self.assertFalse(view["so_simuladas"])
        self.assertIn("não conhece mais", view["tabelas"][0]["fonte"])

    async def test_what_is_left_follows_the_reservations(self):
        approve(self, A, question_limit=1000, person_day_limit=10_000, company_day_limit=10_000)
        rooms = []
        for _ in range(10):
            rooms.append((await self.usage())["limites"][0]["situacao"])
            await self.spend(1000)
        day = (await self.usage())["limites"][0]
        self.assertEqual(rooms, ["livre"] * 8 + ["perto"] * 2)  # avisa a partir de 80%
        self.assertEqual((day["situacao"], Decimal(day["resta"])), ("esgotado", 0))
        self.assertIsNotNone(await self.spend(1000))  # quem impede é o limite, e não o aviso
        found = await asyncio.gather(*(self.usage() for _ in range(5)))
        self.assertEqual({one["total"]["chamadas"] for one in found}, {10})

    async def test_the_warning_is_the_owner_s_and_changes_no_limit(self):
        early = await self.ana.post(f"{USAGE}/aviso", avisar_em=60)
        self.assertEqual(early.status_code, 422)
        self.assertIn("Defina antes os limites", early.text)  # nada configurado ainda
        approve(self, A)
        self.assertEqual((await self.ana.post(f"{USAGE}/aviso", avisar_em=60)).status_code, 200)
        self.assertEqual((await self.usage())["avisar_em"], 60)
        for wrong in (0, 49, 96, "metade"):
            self.assertEqual((await self.ana.post(f"{USAGE}/aviso", avisar_em=wrong)).status_code, 422)
        last = self.query("SELECT action, outcome FROM audit_events ORDER BY occurred_at DESC, id DESC LIMIT 1")
        self.assertEqual(last, [("assistant_settings.changed", "succeeded")])

    async def test_only_the_owner_and_only_their_company(self):
        approve(self, A)
        await self.spend(usage=KNOWN)
        for person in (HUGO, FABIO):
            tab = await self.signed_in(person, A)
            self.assertEqual((await tab.get(USAGE)).status_code, 403)
            self.assertEqual((await tab.post(f"{USAGE}/aviso", avisar_em=60)).status_code, 403)
        view = await self.usage(await self.signed_in(DAVI, B))
        self.assertEqual((view["total"]["chamadas"], view["por_pessoa"], view["tabelas"]), (0, [], []))
        self.assertEqual({one["situacao"] for one in view["limites"]}, {"sem_limite"})

    async def test_the_period_is_respected(self):
        approve(self, A)
        await self.spend(usage=KNOWN)
        self.query("UPDATE ai_usage SET created_at = created_at - interval '3 days'")
        found = [(await self.usage(days=days))["total"]["chamadas"] for days in (1, 7, 30)]
        self.assertEqual(found, [0, 1, 1])
        whole = await read_spending(self.database, identity(ANA), timedelta(days=1))
        self.assertEqual((whole.ceilings[0].used, whole.ceilings[1].used > 0), (0, True))

    async def test_the_database_refuses_without_the_application(self):
        approve(self, A)
        for person, company in ((HUGO, A), (FABIO, A), (FABIO, B), (None, None)):
            with self.assertRaises(DatabaseFailure):
                async with self.raw(person, company) as session:
                    await session.execute(text("SELECT set_ai_warning(60)"))


if __name__ == "__main__":
    unittest.main()
