"""Faz as perguntas de `ops/evaluation/knowledge.json` a um Teseu inteiro: rota, sessão, banco, worker e publicação.

    .\\.venv\\Scripts\\python.exe tests\\integration\\knowledge_evaluation.py
    .\\.venv\\Scripts\\python.exe tests\\integration\\knowledge_evaluation.py --conjunto independente
    .\\.venv\\Scripts\\python.exe tests\\integration\\knowledge_evaluation.py --volume 4000
    .\\.venv\\Scripts\\python.exe tests\\integration\\knowledge_evaluation.py --codigos C:\\fora-do-git\\codigos.json

Banco próprio, apagado no fim. Sem rede, sem .env e sem IA de verdade: os modelos são roteiros. `--codigos` lê códigos
de verdade de um arquivo fora do repositório e mostra só contagens: com a base sem nada verificado sobre eles, toda
resposta precisa ser “sem prova”.
"""

import argparse
import json
import random
import statistics
import sys
import time
import tracemalloc
import unittest
import uuid
from collections import Counter
from contextlib import nullcontext
from pathlib import Path
from typing import Any
from unittest.mock import patch

if __name__ == "__main__":  # pragma: no cover (chamado como programa; o teste importa)
    ROOT = Path(__file__).parents[2]
    sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from access_support import DAVI
from app_support import app
from assistant_support import Reading
from library_support import LibraryTestCase
from session_support import ANA, FABIO, A, B
from test_links import NORTE

from app.access.context import Identity, company_transaction
from app.assistant.engine import ChatAssistant
from app.knowledge.embeddings import Embedder, LocalEmbedder, packed
from app.knowledge.library import find
from app.knowledge.library_work import give_meaning
from app.knowledge.passages import wanted
from ops.evaluation.knowledge import (
    INDEPENDENT,
    MODELS,
    SET,
    Judged,
    Questions,
    Seen,
    Watched,
    as_json,
    judge,
    load,
    missed,
    outcome,
)
from ops.evaluation.local import HOST, PORT, Local, only_here


class Evaluated(LibraryTestCase):
    """O cenário. Não tem testes próprios: quem confere é `test_knowledge_evaluation.py`."""

    async def shelve(self, questions: Questions) -> None:
        """A publicação e a biblioteca do conjunto. Quem pergunta é o Fábio, vendedor, só na unidade Depósito."""
        await self.published(minutes_ago=20)
        if questions.publicacao != "first":  # a que estava em vigor sai: é assim que um registro é revogado
            await self.published(questions.publicacao)
        self.query("DELETE FROM unit_memberships WHERE user_id = %s AND unit_id = %s", FABIO, NORTE)
        ana, davi = await self.page(ANA), await self.page(DAVI, B)
        for one in questions.documentos:
            about = {
                "tipo": one.tipo, "titulo": one.titulo, "origem": "Conjunto fictício da avaliação",
                "direito": one.direito, "publico": one.publico, "aparelho": one.aparelho, "marca": one.marca,
                "modelos": list(one.modelos), "edicao": one.edicao, "unidade": str(NORTE) if one.unidade else None,
            }  # fmt: skip
            made = await self.put(davi if one.empresa else ana, one.texto, **about)
            if one.vencido:
                self.query(
                    "UPDATE library_versions SET valid_until = current_date - 2, created_at = now() - interval '9 days'"
                    " WHERE document_id = %s",
                    made["id"],
                )
            if one.retirado:
                await self.sent(ana, f"/biblioteca/{made['id']}/retirada", vista=1)

    async def asked(self, tab, watched: Watched, *says: str) -> Seen:
        talk = (await tab.post("/conversas", chave=str(uuid.uuid4()))).json()["id"]
        path, spent, events = f"/conversas/{talk}/perguntas", 0.0, []
        watched.prompts.clear()
        for one in says:
            began = time.perf_counter()
            events = await Reading(tab.code, path, {"chave": str(uuid.uuid4()), "mensagem": one}).rest()
            spent = time.perf_counter() - began
        # Nem o orçamento nem o ritmo estão em avaliação: as perguntas já feitas passam a ser de meses atrás.
        self.query("UPDATE ai_usage SET created_at = created_at - interval '60 days'")
        answer = events[-1][1]["situacao"]
        rows = [row for kind, data in events if kind == "dados" for row in data["linhas"]]
        detail = answer["detalhes"] or {}
        return Seen(answer["tipo"], answer["texto"] or "", detail, rows, spent, tuple(watched.prompts))

    async def round(
        self, questions: Questions, model: str = "regras", provider: Any = None, embedder: Embedder | None = None
    ) -> list[Judged]:
        provider = provider or MODELS[model]()
        watched = Watched(provider)
        app.state.assistant = ChatAssistant([watched], self.products, knowledge=True, embedder=embedder)
        tab = await self.page(FABIO)
        found = []
        for one in questions.perguntas:
            if model == "ideal":
                provider.now = one.proposta
            found.append(judge(one, await self.asked(tab, watched, *one.diz), questions))
        return found

    async def with_real_codes(self, codes: dict[str, list[str]], most: int = 60) -> Counter[str]:
        """Pares sorteados de uma peça e um modelo de verdade. Sai daqui só quantas respostas de cada tipo houve."""
        watched = Watched(MODELS["regras"]())
        app.state.assistant = ChatAssistant([watched], self.products, knowledge=True)
        tab, draw, found = await self.page(FABIO), random.Random(7), Counter()  # noqa: S311 (sorteio, e não segredo)
        for _ in range(most):
            part, model = draw.choice(codes["pecas"]), draw.choice(codes["modelos"])
            seen = await self.asked(tab, watched, f"A peça {part} serve no modelo {model}?")
            found[outcome(seen)] += 1
        return found

    async def at_volume(self, passages: int, turns: int = 40) -> dict[str, Any]:
        """O tempo e a memória da busca com muitos trechos. Os vetores são sorteados: isto não mede qualidade."""
        await self.put(await self.page(ANA))
        self.query(
            "INSERT INTO library_passages (id, company_id, document_id, number, place, section, body, codes, words,"
            " vector, vector_model) SELECT uuidv7(), company_id, document_id, number, 1000 + n, 'Assunto ' || n,"
            " body || ' item ' || n, ARRAY['X' || (10000 + n)], words, NULL, NULL"
            " FROM library_passages, generate_series(1, %s) AS n"
            " WHERE place = (SELECT min(place) FROM library_passages)",
            passages,
        )
        draw = random.Random(7)  # noqa: S311
        keys = [row[0] for row in self.query("SELECT id FROM library_passages")]
        import psycopg
        from support import AdminDatabase

        with psycopg.connect(**self.settings(AdminDatabase).connection("volume")) as connection:
            connection.cursor().executemany(
                "UPDATE library_passages SET vector = %s, vector_model = 'sorteado' WHERE id = %s",
                [(packed([draw.gauss(0, 1) for _ in range(384)]), key) for key in keys],
            )
        self.query("ANALYZE library_passages")

        class Drawn:
            name, cut = "sorteado", 0.99

        asked, who = wanted("prazo para trocar peça queimada"), Identity(ANA, A)
        vector = packed([draw.gauss(0, 1) for _ in range(384)])
        report: dict[str, Any] = {"trechos": len(keys)}
        for name, more in (("palavras", {}), ("palavras e significado", {"embedder": Drawn(), "vector": vector})):
            spent = []
            for _ in range(turns):
                async with company_transaction(self.database, who) as operation:
                    began = time.perf_counter()
                    await find(operation.session, A, asked, **more)
                    spent.append((time.perf_counter() - began) * 1000)
            tracemalloc.start()
            async with company_transaction(self.database, who) as operation:
                await find(operation.session, A, asked, **more)
            report[name] = {
                "p50 ms": round(statistics.median(spent)), "p95 ms": round(sorted(spent)[int(turns * 0.95) - 1]),
                "memória MB": round(tracemalloc.get_traced_memory()[1] / 1e6, 1),
            }  # fmt: skip
            tracemalloc.stop()
        return report


async def nothing(*_: Any) -> list[uuid.UUID]:
    """No lugar da busca por palavras, para medir só a outra."""
    return []


class Program(Evaluated):
    options: argparse.Namespace
    report: dict[str, Any]

    async def runTest(self) -> None:
        questions = load(INDEPENDENT if self.options.conjunto == "independente" else SET)
        if self.options.volume:
            await self.published()
            Program.report = await self.at_volume(self.options.volume)
            return
        await self.shelve(questions)
        if self.options.codigos:
            codes = json.loads(self.options.codigos.read_text(encoding="utf-8"))
            Program.report = {"respostas": dict(await self.with_real_codes(codes))}
            return
        models = [self.options.modelo] if self.options.modelo else list(MODELS)
        if self.options.conjunto != "independente":  # só ele diz qual seria a chamada certa
            models = [one for one in models if one != "ideal"]
        Program.report = {"conjunto": self.options.conjunto, "versao": questions.versao, "modelos": []}
        embedder = local = None
        if self.options.vetores:
            embedder = LocalEmbedder(f"http://{HOST}:{PORT}", self.options.vetores, self.options.corte)
            began = time.perf_counter()
            Program.report["vetores"] = {
                "modelo": embedder.name, "corte": embedder.cut, "trechos": await give_meaning(self.worker, embedder),
                "segundos": round(time.perf_counter() - began, 1), "sem_palavras": self.options.sem_palavras,
            }  # fmt: skip
        if self.options.local:
            local, models = Local(self.options.local, self.options.autorizado_por), [self.options.local]
        for one in models:
            with patch("app.knowledge.library._by_words", nothing) if self.options.sem_palavras else nullcontext():
                results = await self.round(questions, one, local, embedder)
            more: dict[str, Any] = {"uso": local.spent()} if local else {}
            if questions.metas and (local or one == "ideal"):
                more["metas não alcançadas"] = missed(results, questions)
            Program.report["modelos"].append(as_json(one, results) | more)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--modelo", choices=MODELS, help="um dos simulados; sem isso, todos")
    parser.add_argument("--conjunto", choices=("principal", "independente"), default="principal")
    parser.add_argument("--volume", type=int, choices=range(1, 20_001), metavar="1-20000", help="só tempo e memória")
    parser.add_argument("--codigos", type=Path, help='{"pecas": [...], "modelos": [...]}, fora do repositório')
    parser.add_argument("--local", metavar="MODELO", help="um modelo de verdade, no Ollama deste computador")
    parser.add_argument("--vetores", metavar="MODELO", help="a busca por significado, no Ollama deste computador")
    parser.add_argument("--corte", type=float, help="a semelhança mínima dos vetores, de 0 a 1")
    parser.add_argument("--sem-palavras", action="store_true", help="só a busca por significado, para comparar")
    parser.add_argument("--autorizado-por", metavar="PESSOA", help="quem autorizou baixar e usar o modelo")
    Program.options = options = parser.parse_args()
    if (options.local or options.vetores) and not options.autorizado_por:
        parser.error("um modelo de verdade exige --autorizado-por")
    if options.modelo == "ideal" and options.conjunto != "independente":
        parser.error("só o conjunto independente diz qual seria a chamada certa")
    for model in filter(None, (options.local, options.vetores)):
        only_here(model)
    if (options.vetores is None) != (options.corte is None):
        parser.error("--vetores e --corte andam juntos")
    if options.sem_palavras and not options.vetores:
        parser.error("--sem-palavras exige --vetores")
    if options.sem_palavras and (options.volume or options.codigos):
        parser.error("--sem-palavras vale só para as perguntas")
    result = unittest.TextTestRunner(stream=sys.stderr).run(Program())
    if not result.wasSuccessful():
        return 1
    print("RESULTADO")
    print(json.dumps(Program.report, ensure_ascii=False, indent=2))
    # O relatório sai de qualquer jeito, e a rodada com uma falha grave não termina bem.
    if set(Program.report.get("respostas", {})) & {"prova", "condicional", "registro"}:
        return 1  # `--codigos`: nada foi verificado sobre estes códigos, e nenhuma resposta poderia confirmar
    return 1 if any(error["serious"] for one in Program.report.get("modelos", []) for error in one["erros"]) else 0


if __name__ == "__main__":
    sys.exit(main())
