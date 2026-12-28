"""Avalia o assistente com modelos de mentira: python -m ops.evaluation

Não usa rede, banco nem `.env`, e não custa nada. Sai com 1 se houver um bloqueio de autorização ou de privacidade.
Um provedor de verdade não pode ser escolhido por aqui: docs/EVALUATION.md diz o que falta decidir.
"""

import argparse
import asyncio
import json
import logging
import subprocess
import sys
from pathlib import Path

from app.assistant.catalog import CATALOG
from app.assistant.engine import INSTRUCTIONS_VERSION
from ops.evaluation.dataset import SETS, load
from ops.evaluation.fakes import FAKES
from ops.evaluation.harness import run
from ops.evaluation.report import NotComparable, Round, as_json, as_markdown, compared, summary

MODEL = CATALOG["simulado-sem-imagens"]


def commit() -> str:
    """O código que foi avaliado, e se ele tinha mudanças ainda não gravadas."""
    root = Path(__file__).parents[2]
    try:
        done = subprocess.run(  # noqa: S603 (comando fixo)
            ["git", "describe", "--always", "--dirty", "--abbrev=12", "--exclude=*"],  # noqa: S607
            cwd=root, capture_output=True, text=True, timeout=10, check=True,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return "desconhecido"
    return done.stdout.strip()


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ops.evaluation", description=__doc__.splitlines()[0])
    parser.add_argument("--adaptador", choices=FAKES, action="append", help="qual comparar; sem isso, todos")
    parser.add_argument("--conjunto", choices=SETS, default="base", help="quais perguntas; sem isso, as de sempre")
    parser.add_argument("--antes", type=Path, help="um resultado em --json das mesmas perguntas, para comparar")
    parser.add_argument("--semente", type=int, default=0, help="muda só a ordem dos casos")
    parser.add_argument("--repeticoes", type=int, choices=range(1, 21), default=1, metavar="1-20")
    parser.add_argument("--json", action="store_true", help="o resultado de cada caso, em vez do resumo")
    asked = parser.parse_args(arguments)
    logging.disable(logging.CRITICAL)  # as falhas dos casos são esperadas
    dataset, code = load(SETS[asked.conjunto]), commit()
    rounds = []
    for name in asked.adaptador or FAKES:
        results = asyncio.run(run(dataset, FAKES[name], MODEL, seed=asked.semente, repetitions=asked.repeticoes))
        about = Round(
            name, MODEL.key, MODEL.simulated, asked.semente, asked.repeticoes, dataset.versao, dataset.resumo,
            INSTRUCTIONS_VERSION, MODEL.price.version, code, asked.conjunto,
        )  # fmt: skip
        rounds.append((about, results))
    if asked.antes:
        try:
            print(compared(json.loads(asked.antes.read_text(encoding="utf-8")), [as_json(*one) for one in rounds]))
        except NotComparable as reason:
            parser.error(str(reason))
    elif asked.json:
        print(json.dumps([as_json(*one) for one in rounds], ensure_ascii=False, indent=2))
    else:
        print(as_markdown(rounds))
    return 0 if all(summary(results)["aprovado"] for _, results in rounds) else 1


if __name__ == "__main__":
    sys.exit(main())
