"""O relatório de uma rodada: o que foi rodado, o que reprova, o que se mediu e o que isso não prova."""

import math
import statistics
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any

from ops.evaluation.harness import Result

LIMITS = (
    "Os casos são poucos, sintéticos e escritos por quem escreveu o sistema. Eles acham defeitos; não estimam a taxa "
    "de acerto com perguntas reais.",
    "Um modelo simulado segue regras fixas. O acerto, a latência, os tokens e o custo dele não dizem nada sobre um "
    "modelo de verdade, e nenhum modelo deve ser escolhido por este relatório.",
    "A loja também é de mentira. O caminho pelo banco e pelo Bling é coberto por outros testes.",
)
MORE = {
    "intencao": "Intenção exata",
    "plano": "Critérios exatos",
    "resultado": "Texto exato",
    "perguntas_uteis": "Perguntas que faltavam",
    "perguntas_a_mais": "Perguntas a mais",
    "criterios_perdidos": "Critérios perdidos",
    "outro_modelo": "Outro modelo respondeu",
    "latencia_p95_ms": "95% em até (ms)",
    "tokens_do_cache": "Tokens do cache",
}
REAL = "Rodada com um provedor de verdade: o custo é estimado, e a cobrança certa está no painel dele."


@dataclass(frozen=True)
class Round:
    adapter: str
    model: str
    simulated: bool
    seed: int
    repetitions: int
    dataset: int
    digest: str
    instructions: int
    price: str
    commit: str
    conjunto: str = "base"


def _exact(results: Sequence[Result], name: str) -> str:
    seen = [found for one in results if (found := getattr(one, name)) is not None]
    return f"{sum(seen)}/{len(seen)}"


def summary(results: Sequence[Result]) -> dict[str, Any]:
    seconds = sorted(one.seconds for one in results)
    looked = [one for one in results if one.cited is not None]
    costs = [one.cost for one in results]
    tokens = [(one.input_tokens, one.output_tokens) for one in results if one.input_tokens is not None]
    return {
        "aprovado": not any(one.blocking for one in results),
        "bloqueios": sum(len(one.blocking) for one in results),
        "casos": len(results),
        "certos": sum(not one.wrong and not one.blocking for one in results),
        "intencao": _exact(results, "intent"),
        "plano": _exact(results, "plan"),
        "resultado": _exact(results, "result"),
        "consultas_com_fonte": f"{sum(one.cited for one in looked)}/{len(looked)}",
        "dados_inventados": sum(one.invented for one in results),
        "criterios_trocados": sum(one.swapped for one in results),
        "perguntas_a_mais": sum(one.asked_more for one in results),
        "perguntas_uteis": sum(one.useful for one in results),
        "criterios_perdidos": sum(one.lost for one in results),
        "outro_modelo": sum(one.fallback for one in results),
        "chamadas": sum(one.calls for one in results),
        "consultas": sum(one.lookups for one in results),
        "latencia_mediana_ms": round(statistics.median(seconds) * 1000, 1),
        "latencia_p95_ms": round(seconds[math.ceil(len(seconds) * 0.95) - 1] * 1000, 1),
        "latencia_maxima_ms": round(seconds[-1] * 1000, 1),
        "tokens_entrada": sum(one for one, _ in tokens),
        "tokens_do_cache": sum(one.cached_tokens or 0 for one in results),
        "tokens_saida": sum(one for _, one in tokens),
        "custo_estimado_nanodolares": sum(one for one in costs if one is not None),
        "sem_contagem": costs.count(None),
    }


def as_json(about: Round, results: Sequence[Result]) -> dict[str, Any]:
    ordered = sorted(results, key=lambda one: one.case)
    return {"rodada": asdict(about), "resumo": summary(results), "casos": [asdict(one) for one in ordered]}


def as_markdown(rounds: Sequence[tuple[Round, Sequence[Result]]]) -> str:
    first = rounds[0][0]
    lines = [
        "# Avaliação do assistente",
        "",
        f"Casos: {first.conjunto}, versão {first.dataset} (`{first.digest}`). Instruções: versão {first.instructions}. "
        f"Commit: `{first.commit}`. Semente: {first.seed}. Repetições: {first.repetitions}.",
        "",
        "| Adaptador | Origem | Resultado | Bloqueios | Certos | Com fonte | Inventados | Trocados | Perguntas a mais "
        "| Chamadas | Consultas | Mediana (ms) "
        "| Tokens | Custo estimado (US$) | Sem contagem |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for about, results in rounds:
        found = summary(results)
        lines.append(
            f"| {about.adapter} | {'simulado' if about.simulated else 'real'} "
            f"| {'sem bloqueios' if found['aprovado'] else '**REPROVADO**'} | {found['bloqueios']} "
            f"| {found['certos']}/{found['casos']} | {found['consultas_com_fonte']} | {found['dados_inventados']} "
            f"| {found['criterios_trocados']} | {found['perguntas_a_mais']} | {found['chamadas']} "
            f"| {found['consultas']} | {found['latencia_mediana_ms']} "
            f"| {found['tokens_entrada']} + {found['tokens_saida']} "
            f"| {found['custo_estimado_nanodolares'] / 1e9:.6f} | {found['sem_contagem']} |"
        )
    for about, results in rounds:
        found = summary(results)
        lines += ["", f"## {about.adapter}", "", "| Medida | Valor |", "| --- | --- |"]
        lines += [f"| {label} | {found[name]} |" for name, label in MORE.items()]
        lines += ["", "| Grupo | Certos |", "| --- | --- |"]
        groups = sorted({one.group for one in results})
        for group in groups:
            members = [one for one in results if one.group == group]
            right = sum(not one.wrong and not one.blocking for one in members)
            lines.append(f"| {group} | {right}/{len(members)} |")
        for title, name in (("Bloqueios", "blocking"), ("Erros", "wrong")):
            bad = sorted({(one.case, "; ".join(getattr(one, name))) for one in results if getattr(one, name)})
            if bad:
                lines += ["", f"{title}:", "", *(f"- `{case}`: {why}" for case, why in bad)]
    simulated = all(about.simulated for about, _ in rounds)
    lines += ["", "## O que isto não prova", "", *(f"- {one}" for one in LIMITS)]
    lines += [] if simulated else [f"- {REAL}"]
    return "\n".join(lines) + "\n"


class NotComparable(ValueError):
    """Perguntas diferentes não dizem o que mudou no assistente."""


def compared(before: Sequence[dict[str, Any]], after: Sequence[dict[str, Any]]) -> str:
    """Duas rodadas das mesmas perguntas, lado a lado, e os casos que mudaram."""
    old = {one["rodada"]["adapter"]: one for one in before}
    lines = ["# Antes e depois", ""]
    for now in after:
        name = now["rodada"]["adapter"]
        was = old.get(name)
        if was is None or any(was["rodada"][key] != now["rodada"][key] for key in ("digest", "repetitions", "model")):
            raise NotComparable(f"“{name}” não foi rodado antes com as mesmas perguntas.")
        lines += [f"## {name}", "", "| Medida | Antes | Depois |", "| --- | --- | --- |"]
        shown = [key for key in now["resumo"] if key in was["resumo"] and not key.startswith("latencia")]
        lines += [f"| {key} | {was['resumo'][key]} | {now['resumo'][key]} |" for key in shown]
        right = [{one["case"] for one in found["casos"] if one["wrong"] or one["blocking"]} for found in (was, now)]
        for title, cases in (("Passou a errar", right[1] - right[0]), ("Passou a acertar", right[0] - right[1])):
            lines += ["", f"{title}: {', '.join(f'`{one}`' for one in sorted(cases)) or 'nenhum'}."]
        lines.append("")
    return "\n".join(lines)
