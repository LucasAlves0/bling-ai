"""Quem aprova modelos, o que cada pessoa vê deles e o que acontece ao desligar o assistente."""

import asyncio
import unittest
import uuid

from access_support import DAVI, HUGO, identity
from app_support import app
from assistant_support import AssistantTestCase, Reading
from psycopg.errors import CheckViolation
from session_support import FABIO, A, B, approve
from sqlalchemy import text

from app.access.context import company_transaction
from app.assistant.contracts import Ended, Finish, TextDelta
from app.assistant.engine import ChatAssistant
from app.assistant.simulated import SimulatedProvider
from app.database.errors import DatabaseFailure

BUDGET = {
    "por_pergunta": "0.05",
    "pessoa_por_dia": "0.5",
    "empresa_por_dia": "1",
    "empresa_por_mes": "10",
    "perguntas_por_minuto": 20,
}


class Waiting(SimulatedProvider):
    """Escreve um trecho e só termina quando o teste deixar."""

    def __init__(self) -> None:
        super().__init__()
        self.go = asyncio.Event()
        self.asked = 0

    async def stream(self, model, prompt, *, seconds):
        self.asked += 1
        yield TextDelta("Olá. Vou")  # só uma frase inteira aparece
        await self.go.wait()
        yield Ended(Finish.COMPLETE)


class SettingsTests(AssistantTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.provider = Waiting()
        self.replace(app.state, "assistant", ChatAssistant([self.provider, SimulatedProvider("simulado-b")]))

    async def save(self, tab=None, version: int = 0, status: int = 200, **more):
        body = {"versao": version, "ligado": True, "reserva": False, "modelos": ["simulado"], "limites": BUDGET, **more}
        answer = await (tab or self.ana).post("/assistente/configuracao", **body)
        self.assertEqual(answer.status_code, status, answer.text)
        return answer.json()

    async def choices(self, tab=None) -> dict:
        return (await (tab or self.ana).get("/assistente/modelos")).json()

    async def test_nothing_is_on_until_the_owner_decides(self):
        self.assertEqual(
            await self.choices(),
            {"ligado": False, "anexos": False, "internet": False, "modelos": [], "indisponiveis": []},
        )
        conversation = await self.new()
        refused = await self.ana.post(
            f"/conversas/{conversation}/perguntas", chave=str(uuid.uuid4()), mensagem="Quanto vendemos?"
        )
        self.assertEqual((refused.status_code, "desligado" in refused.json()["detail"]), (409, True))
        self.assertEqual((await self.view(conversation))["perguntas"], [])  # recusada antes de guardar
        self.assertEqual(self.provider.asked, 0)

    async def test_the_owner_approves_and_the_team_chooses_among_those(self):
        await self.save(modelos=["simulado-reserva", "simulado"], reserva=True)
        found = (await self.ana.get("/assistente/configuracao")).json()
        self.assertEqual((found["versao"], found["ligado"], found["reserva"]), (1, True, True))
        known = {one["id"]: (one["aprovado"], one["instalado"]) for one in found["modelos"]}
        self.assertEqual(list(known)[:2], ["simulado-reserva", "simulado"])
        self.assertEqual(known["openai-gpt-6-luna"], (False, False))  # sem a chave no servidor
        fabio = await self.signed_in(FABIO, A)
        self.assertEqual(
            [one["id"] for one in (await self.choices(fabio))["modelos"]], ["simulado-reserva", "simulado"]
        )
        self.assertNotIn("versao", await self.choices(fabio))
        await self.save(version=1, modelos=["openai-gpt-6-luna", "simulado"])  # aprovado, e sem a chave no servidor
        found = await self.choices(fabio)
        self.assertEqual([one["id"] for one in found["modelos"]], ["simulado"])
        self.assertEqual(found["indisponiveis"], [{"nome": "GPT-6 Luna", "motivo": "sem_provedor"}])

    async def test_only_the_owner_of_this_company(self):
        for person in (FABIO, HUGO):  # vendedor e administrador
            tab = await self.signed_in(person, A)
            self.assertEqual((await tab.get("/assistente/configuracao")).status_code, 403)
            await self.save(tab, status=403)
            self.assertEqual((await tab.post("/assistente/desligamento")).status_code, 403)
        await self.save()
        davi = await self.signed_in(DAVI, B)
        self.assertFalse((await self.choices(davi))["ligado"])
        self.assertEqual((await davi.get("/assistente/configuracao")).json()["versao"], 0)

    async def test_the_bank_also_refuses_who_is_not_the_owner(self):
        for statement in (
            "SELECT save_assistant_settings(0, true, true, '{simulado}', 1, 1, 1, 1, 1::smallint)",
            "INSERT INTO assistant_settings VALUES (:a, true, true, '{}', 1, now())",
        ):
            with self.subTest(statement=statement), self.assertRaises(DatabaseFailure):
                async with company_transaction(self.database, identity(HUGO)) as operation:
                    await operation.session.execute(text(statement), {"a": A} if ":a" in statement else {})

    async def test_an_old_screen_changes_nothing(self):
        await self.save()
        await self.save(version=0, status=409, modelos=["simulado-reserva"])
        await self.save(version=1, modelos=["simulado-reserva"])
        first, second = await asyncio.gather(
            *(self.ana.post("/assistente/configuracao", versao=2, ligado=True, reserva=value, modelos=["simulado"],
                             limites=BUDGET)
              for value in (True, False))
        )  # fmt: skip
        self.assertEqual(sorted((first.status_code, second.status_code)), [200, 409])
        trail = self.query("SELECT action, outcome FROM audit_events WHERE company_id = %s ORDER BY id", A)
        self.assertEqual({action for action, _ in trail}, {"assistant_settings.changed"})
        self.assertEqual(
            sorted(outcome for _, outcome in trail), ["failed", "failed", "succeeded", "succeeded", "succeeded"]
        )

    async def test_only_known_models_and_never_on_without_one(self):
        for modelos in ([], ["nao-existe"], ["simulado", "simulado"]):
            await self.save(modelos=modelos, status=422)
        await self.save(modelos=["Nome Inválido"], status=422)

    async def test_no_limits_no_assistant(self):
        await self.save(limites=None, status=422)
        await self.save(ligado=False, limites=None)
        for change in (
            {"por_pergunta": "0"},
            {"por_pergunta": "0.6"},
            {"por_pergunta": "0.00001"},
            {"empresa_por_mes": "0.9"},
            {"perguntas_por_minuto": 0},
        ):
            await self.save(version=1, limites=BUDGET | change, status=422)
        await self.save(version=1)
        found = (await self.ana.get("/assistente/configuracao")).json()["limites"]
        self.assertEqual(
            {name: float(value) for name, value in found.items()}, {k: float(v) for k, v in BUDGET.items()}
        )
        with self.assertRaises(CheckViolation):  # nem pelo banco
            self.query("UPDATE assistant_settings SET company_month_limit = NULL WHERE company_id = %s", A)

    async def test_turning_off_stops_what_is_being_written(self):
        await self.save()
        conversation = await self.new()
        kept = self.ask(conversation)
        passing = Reading(self.ana.code, "/conversa-temporaria", {"mensagem": "Oi"})
        for reading in (kept, passing):
            self.assertEqual((await reading.event())[0], "inicio")
            self.assertEqual((await reading.event())[0], "texto")
        self.assertEqual((await self.ana.post("/assistente/desligamento")).status_code, 200)
        self.assertEqual((await self.last(conversation))["estado"], "interrompida")
        self.provider.go.set()
        for reading in (kept, passing):
            name, end = (await reading.rest())[-1]
            self.assertEqual(name, "fim")
            self.assertIsNone(end["situacao"]["texto"])
        self.assertEqual(self.value("SELECT count(*) FROM chat_temporary_runs"), 0)
        # Quem quer parar não depende da versão na tela, e desligar de novo não é um erro.
        self.assertEqual((await self.ana.post("/assistente/desligamento")).status_code, 200)

    async def test_the_other_company_keeps_writing(self):
        for company in (A, B):
            approve(self, company)
        davi = await self.signed_in(DAVI, B)
        conversation = await self.new(davi)
        reading = self.ask(conversation, tab=davi)
        await reading.event()
        await self.ana.post("/assistente/desligamento")
        self.provider.go.set()
        self.assertEqual((await reading.rest())[-1][1]["situacao"]["estado"], "concluida")

    async def test_the_chosen_model_is_the_one_that_answers(self):
        approve(self, A, "simulado", "simulado-reserva")
        conversation = await self.new()
        path = f"/conversas/{conversation}/perguntas"
        body = {"chave": str(uuid.uuid4()), "mensagem": "Oi", "modelo": "simulado-reserva"}
        end = (await Reading(self.ana.code, path, body).rest())[-1][1]
        self.assertEqual(end["situacao"]["detalhes"]["modelo"]["nome"], "Simulado de reserva")
        self.assertEqual(self.provider.asked, 0)
        body |= {"chave": str(uuid.uuid4()), "modelo": "openai-gpt-6-luna"}
        self.assertEqual((await self.ana.post(path, **body)).status_code, 409)


if __name__ == "__main__":
    unittest.main()
