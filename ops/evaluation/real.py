"""Compara modelos pagos nas perguntas inventadas: python -m ops.evaluation.real MODELO --autorizado-por "Nome"

**Custa dinheiro.** Cada rodada reserva o pior caso de cada chamada e para antes do teto. A chave é digitada escondida:
não vem do `.env`, não vai para o histórico do terminal e não fica em arquivo nenhum. Só saem as perguntas de
`ops/evaluation`, que não têm nada da loja.
"""

import argparse
import asyncio
import getpass
import json
import logging
import sys
from decimal import Decimal, InvalidOperation

import httpx2
from pydantic import SecretStr

from app.assistant.assembly import PROVIDERS
from app.assistant.catalog import CATALOG
from app.assistant.engine import INSTRUCTIONS_VERSION
from ops.evaluation.__main__ import commit
from ops.evaluation.dataset import SETS, load
from ops.evaluation.harness import Authorization, Exhausted, run
from ops.evaluation.report import Round, as_json, as_markdown, summary

# A comparação autorizada em 30/12/2026: US$ 4 no total, para estes dois. Uma rodada para cada um cabe nele.
MODELS = ("anthropic-haiku-5.5", "openai-gpt-6-luna")
MOST = Decimal(2)
NANO = 10**9


def _ceiling(text: str) -> Decimal:
    try:
        amount = Decimal(text.replace(",", "."))
    except InvalidOperation:
        raise argparse.ArgumentTypeError("diga um valor em dólares, como 0,50") from None
    if not amount.is_finite() or not 0 < amount <= MOST:
        raise argparse.ArgumentTypeError(f"o teto de uma rodada vai até US$ {MOST}")
    return amount


def main(arguments: list[str] | None = None, transport: httpx2.AsyncBaseTransport | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ops.evaluation.real", description=__doc__.splitlines()[0])
    parser.add_argument("modelo", choices=MODELS)
    parser.add_argument("--autorizado-por", required=True, help="quem deixou gastar")
    parser.add_argument("--teto", type=_ceiling, default=Decimal("0.50"), metavar="US$", help="até 2; sem isso, 0,50")
    parser.add_argument("--conjunto", choices=SETS, default="base")
    parser.add_argument("--semente", type=int, default=0, help="muda só a ordem dos casos")
    parser.add_argument("--repeticoes", type=int, choices=range(1, 11), default=1, metavar="1-10")
    parser.add_argument("--json", action="store_true", help="o resultado de cada caso, em vez do resumo")
    asked = parser.parse_args(arguments)
    if not asked.autorizado_por.strip():
        parser.error("diga o nome de quem autorizou")
    model = CATALOG[asked.modelo]
    make = PROVIDERS[model.provider]
    key = SecretStr(getpass.getpass(f"Chave da API para {model.label} (não aparece): ").strip())
    if not key.get_secret_value():
        parser.error("sem a chave, nada foi enviado")
    dataset, code = load(SETS[asked.conjunto]), commit()
    allowed = Authorization(asked.autorizado_por, int(asked.teto * NANO))
    before = logging.root.manager.disable
    logging.disable(logging.CRITICAL)  # as falhas dos casos são esperadas
    try:
        results = asyncio.run(
            run(
                dataset, lambda: make(key, transport), model,
                seed=asked.semente, repetitions=asked.repeticoes, authorization=allowed,
            )
        )  # fmt: skip
    except Exhausted:
        print("O teto acabou antes do fim, e uma rodada pela metade não é um resultado. Confira o gasto no provedor.")
        return 2
    finally:
        logging.disable(before)
    if not any(one.output_tokens for one in results):
        print("Nenhuma chamada foi respondida: confira a chave e o acesso ao modelo. Isto não é um resultado.")
        return 2
    about = Round(
        model.api_name, model.key, False, asked.semente, asked.repeticoes, dataset.versao, dataset.resumo,
        INSTRUCTIONS_VERSION, model.price.version, code, asked.conjunto,
    )  # fmt: skip
    print(
        json.dumps(as_json(about, results), ensure_ascii=False, indent=2)
        if asked.json
        else as_markdown([(about, results)])
    )
    return 0 if summary(results)["aprovado"] else 1


if __name__ == "__main__":
    sys.exit(main())
