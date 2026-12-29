"""Antes de homologar: o acesso que acaba no meio de tudo, e o banco que derruba todas as conexões.

Cada peça já tem os próprios testes. Aqui elas acontecem juntas, com barreiras no lugar de esperas: a resposta já
começou, o arquivo já está em análise e a venda já chegou quando a mudança acontece.

    $env:READINESS_REPORT = "retomada.json"  # opcional: os tempos da retomada, medidos nesta máquina
"""

import asyncio
import json
import logging
import os
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import test_whole_teseu
from app_support import app
from assistant_support import Reading
from attachment_samples import PretendReader, PretendScanner, manual
from invitation_support import PASSWORD
from session_support import FABIO, A
from store_support import DONE, SECRETS, X, Y

from app.assistant.engine import ChatAssistant
from app.attachments.processing import Processing

QUESTION = "Tem estoque do código 0012-A para o cliente Fulano Inventado?"
MARK = "MARCA-SO-DESTE-ARQUIVO"


class Held(PretendScanner):
    """Começa a analisar e espera, para algo mudar no meio."""

    def __init__(self) -> None:
        super().__init__()
        self.begun, self.go = asyncio.Event(), asyncio.Event()

    async def scan(self, content):
        self.begun.set()
        await self.go.wait()
        return await super().scan(content)


class Kept(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(logging.Formatter().format(record))  # com a pilha do erro, se houver


class ReadinessTests(test_whole_teseu.WholeTests):
    test_two_stores_with_the_same_codes_from_the_sale_to_the_panel = None
    test_changing_company_in_the_middle_of_an_answer = None
    test_one_provider_down_and_the_budget_at_the_edge = None

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.temporary = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(tempfile, "tempdir", str(self.temporary)))
        self.kept = Kept()
        for name in ("app", "uvicorn", "uvicorn.error"):  # o worker escreve no primeiro, e a API, no último
            mine = logging.getLogger(name)
            self.enterContext(patch.multiple(mine, level=logging.DEBUG, propagate=True))
            mine.manager._clear_cache()
        logging.getLogger().addHandler(self.kept)
        self.addCleanup(logging.getLogger().removeHandler, self.kept)

    async def busy(self):
        """Fábio com uma sugestão aberta, uma resposta começada, um arquivo em análise e outra venda já avisada."""
        self.owner, self.seller = (await self.ready())[A]
        await self.sold(A, 501, X, status=6, name="ev-1")
        await self.work(self.projection)
        self.assertEqual(len((await self.seller.get("/sugestoes")).json()["sugestoes"]), 1)

        self.provider = test_whole_teseu.Gated()
        app.state.assistant = ChatAssistant([self.provider], self.products)
        self.talked = await self.started(self.seller)
        body = {"chave": str(uuid.uuid4()), "mensagem": QUESTION, "anexos": []}
        self.reading = Reading(self.seller.code, f"/conversas/{self.talked}/perguntas", body)
        await asyncio.wait_for(self.provider.begun.wait(), 30)

        self.scanner = Held()
        self.processing = Processing(self.worker, self.scanner, reader=PretendReader())
        self.filed = await self.started(self.seller)
        sent = await self.seller.upload(
            f"/conversas/{self.filed}/anexos",
            manual(f"Código: 0012-A\n{MARK}"),
            **{"x-anexo-chave": str(uuid.uuid4()), "x-anexo-nome": "arquivo"},
        )
        self.assertEqual(sent.status_code, 200, sent.text)
        self.file = sent.json()["id"]
        self.analysing = asyncio.create_task(self.processing.turn())
        await asyncio.wait_for(self.scanner.begun.wait(), 30)

        await self.sold(A, 502, X, status=6, name="ev-2")  # avisada, e ainda na fila

    def nothing_leaked(self) -> None:
        """Nem o que a pessoa escreveu, nem o que o arquivo diz, nem o que abre alguma coisa."""
        text = "\n".join(self.kept.lines)
        self.assertIn("Worker pronto", text)  # os logs foram mesmo guardados
        for name, secret in {
            "pergunta": "Fulano Inventado",
            "arquivo": MARK,
            "sessão da vendedora": self.seller.code,
            "sessão da proprietária": self.owner.code,
            "senha": PASSWORD,
            "segredo dos avisos": str(SECRETS[A]),
        }.items():
            with self.subTest(name):
                self.assertNotIn(secret, text)
        self.assertEqual([str(one) for one in self.temporary.rglob("*")], [])

    async def test_access_ends_in_the_middle_of_everything(self):
        await self.busy()
        version = (await self.owner.get(f"/equipe/pessoas/{FABIO}")).json()["versao"]
        gone = await self.owner.post(f"/equipe/pessoas/{FABIO}/desligamento", versao=version)
        self.assertEqual(gone.status_code, 200, gone.text)
        self.provider.go.set()
        self.scanner.go.set()
        events = await self.reading.rest()
        await self.analysing
        await self.work(self.projection)

        # Com a conta no lugar, os mesmos eventos trazem o produto: é o que o outro teste confere.
        self.assertEqual([kind for kind, _ in events], ["inicio", "fim"])
        end = events[-1][1]["situacao"]
        self.assertEqual((end["estado"], end["texto"], end["detalhes"]), ("interrompida", None, None))
        for path in (
            "/sessao",
            "/conversas",
            f"/conversas/{self.talked}",
            f"/conversas/{self.filed}/anexos",
            f"/anexos/{self.file}/conteudo",
            "/sugestoes",
            "/painel/alertas",
        ):
            with self.subTest(path):
                self.assertEqual((await self.seller.get(path)).status_code, 401)
        # A venda que já tinha chegado é da loja, e entra. A sugestão seria dele, e não nasce.
        self.assertEqual([one[0] for one in self.offered()], ["501"])
        self.assertEqual(self.value("SELECT count(*) FROM pos_orders WHERE order_ref = '502'"), 1)
        # Sem a conta, o gasto não pode ser acertado: vale a reserva inteira, e nunca zero (docs/ASSISTANT.md).
        self.assertEqual(self.query("SELECT state::text, counted = reserved FROM ai_usage"), [("reserved", True)])
        self.nothing_leaked()

    async def test_every_connection_falls_in_the_middle_of_everything(self):
        await self.busy()
        fell = time.monotonic()
        lost = self.query(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = current_database() AND pid <> pg_backend_pid()"
        )
        self.assertGreater(len(lost), 0)
        self.assertEqual((await self.seller.get("/sugestoes")).status_code, 200)  # ninguém precisa entrar de novo
        answered = time.monotonic() - fell
        self.provider.go.set()
        self.scanner.go.set()
        events = await self.reading.rest()
        self.assertEqual([kind for kind, _ in events], ["inicio", "dados", "fim"])
        self.assertEqual(events[-1][1]["situacao"]["estado"], "concluida")
        await self.analysing
        await self.work(self.projection)
        caught_up = time.monotonic() - fell

        # Nada se perdeu nem se repetiu.
        self.assertEqual(sorted(one[0] for one in self.offered()), ["501", "502"])
        self.assertEqual(self.query("SELECT DISTINCT state::text FROM ai_usage"), [("settled",)])
        (one,) = await self.files(self.seller, self.filed)
        self.assertEqual(one["dados"][1]["lido"], "0012-A")
        await self.sold(A, 502, X, Y, status=DONE, name="ev-3")
        await self.work(self.projection)
        self.assertEqual(len(self.offered()), 2)
        self.assertIn("respondeu em", "\n".join(self.kept.lines))  # também o que a API escreve
        self.nothing_leaked()
        if path := os.environ.get("READINESS_REPORT"):
            found = {"conexoes": len(lost), "primeira_resposta": round(answered, 2), "tudo_em_dia": round(caught_up, 2)}
            await asyncio.to_thread(Path(path).write_text, json.dumps(found), "utf-8")


if __name__ == "__main__":
    unittest.main()
