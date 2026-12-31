"""Mede o buscador próprio (decisão 0009) com perguntas públicas, sem banco e sem modelo.

    python -m ops.web_search_trial http://127.0.0.1:8088 resultado.json

O caminho é o do assistente. Só as perguntas abaixo saem, e nenhuma é da loja. O resultado tem trechos de páginas de
terceiros: ele fica com quem mediu e não entra no repositório. Diz se algo foi achado; se está certo, quem confere é
uma pessoa.
"""

import asyncio
import json
import statistics
import sys
import time
import uuid
from collections import Counter
from pathlib import Path

from app.websearch.contracts import Seen, WebUnavailable
from app.websearch.fetch import NotRead, Reader
from app.websearch.query import Refused, chosen
from app.websearch.service import own

PAUSE = 2  # segundos entre duas perguntas: os buscadores de origem são de outros
QUESTIONS = (
    "o erro E21 da lavadora Electrolux", "o erro OE da lavadora LG", "o erro 4E da lavadora Samsung",
    "o erro F05 da lavadora Brastemp", "a geladeira Brastemp não gela embaixo",
    "a geladeira Consul não para de gelar", "a lavadora não centrifuga", "a lavadora vaza água pela porta",
    "micro-ondas liga e não aquece", "o display do ar condicionado mostra E6",
    "as medidas do rolamento 6204", "o rolamento 6203 da lavadora", "o capacitor de 45uF do compressor",
    "como testar o termostato da geladeira", "como testar a resistência da secadora",
    "a carga de gás R600a da geladeira", "a diferença entre compressor inverter e convencional",
    "a pressão do gás R410a no ar condicionado", "como limpar o filtro da lavadora", "o selo Procel da geladeira",
)  # fmt: skip


class Counting(Reader):
    """O leitor de sempre, que também conta por que uma página não foi aberta."""

    def __init__(self) -> None:
        super().__init__()
        self.said: Counter[str] = Counter()

    async def read(self, url: str):
        try:
            page = await super().read(url)
        except NotRead as exc:
            self.said[str(exc)] += 1
            raise
        self.said["aberta"] += 1
        return page


async def measure(address: str) -> dict:
    web, reader = own(address), Counting()
    if web is None:
        raise SystemExit("Diga o endereço do buscador.")
    web._reader = reader
    rows = []
    for question in QUESTIONS:
        sent, stayed = chosen(f"Pesquise na internet {question}")
        row = {"pergunta": question, "enviado": str(sent), "ficou": stayed, "achados": []}
        rows.append(row)
        if isinstance(sent, Refused):
            continue
        start = time.monotonic()
        try:
            found = await web.look(uuid.uuid4(), sent)
        except WebUnavailable:
            row["falha"] = True
        else:
            row["achados"] = [
                {"site": one.site, "url": one.url, "lida": one.seen is Seen.READ, "titulo": one.title,
                 "trecho": one.excerpt} for one in found.references
            ]  # fmt: skip
        row["segundos"] = round(time.monotonic() - start, 2)
        await asyncio.sleep(PAUSE)
    spent = sorted(row["segundos"] for row in rows if "segundos" in row)
    return {
        "perguntas": len(rows),
        "sem_resposta_do_buscador": sum(row.get("falha", False) for row in rows),
        "com_algum_trecho": sum(bool(row["achados"]) for row in rows),
        "com_pagina_lida": sum(any(one["lida"] for one in row["achados"]) for row in rows),
        "segundos_mediana": statistics.median(spent),
        "segundos_maximo": spent[-1],
        "paginas": dict(reader.said),
        "respostas": rows,
    }


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    measured = asyncio.run(measure(sys.argv[1]))
    Path(sys.argv[2]).write_text(json.dumps(measured, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in measured.items() if key != "respostas"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
