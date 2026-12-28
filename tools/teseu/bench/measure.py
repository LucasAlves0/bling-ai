"""Depois das execuções: o que cada revisor leu, quanto usou, se as citações existem e as métricas."""

import json
import random
from collections import Counter
from datetime import datetime
from pathlib import Path

from tools.teseu.bench import contain
from tools.teseu.report import citations

LABELS = ("match", "duplicate", "valid", "wrong", "unproven")


def results(folder: Path) -> list[dict]:
    """Os achados de uma execução. Um arquivo ausente ou inválido é erro, e não zero achados."""
    found = json.loads((folder / "result.json").read_text(encoding="utf-8-sig"))["findings"]
    if not isinstance(found, list):
        raise ValueError(f"{folder.name}: findings não é uma lista")
    return found


def quoted(folder: Path, finding: dict) -> bool:
    """Todas as citações do achado existem no código entregue ao revisor?"""
    root = (folder / "head").resolve()

    def read(path: str) -> str | None:
        name = (root / path).resolve()
        return name.read_text(encoding="utf-8") if name.is_relative_to(root) and name.is_file() else None

    return bool(finding.get("locations")) and not citations(read, finding)


def blind(runs: dict[str, Path], seed: int) -> tuple[list[dict], dict[str, list]]:
    """Os achados embaralhados, sem dizer de que execução vieram, e o mapa para desfazer depois do julgamento."""
    cards, origin = [], {}
    for name, folder in runs.items():
        cards += [(name, index, finding) for index, finding in enumerate(results(folder))]
    random.Random(seed).shuffle(cards)  # noqa: S311
    shown = []
    for number, (name, index, finding) in enumerate(cards, 1):
        key = f"J{number:03d}"
        origin[key] = [name, index]
        kept = ("title", "severity", "status", "locations", "root_cause", "evidence", "impact", "reproduction")
        shown.append({"card": key, **{field: finding.get(field) for field in kept}})
    return shown, origin


def score(findings: list[str], expected: list[str]) -> dict:
    """`findings` são os rótulos do julgamento: `match:CHAVE`, `duplicate:CHAVE`, `valid`, `wrong` ou `unproven`."""
    kinds = Counter(label.split(":")[0] for label in findings)
    if set(kinds) - set(LABELS):
        raise ValueError(f"rótulo desconhecido: {sorted(set(kinds) - set(LABELS))}")
    matched = {label.split(":", 1)[1] for label in findings if label.startswith("match:")}
    if matched - set(expected):
        raise ValueError(f"defeito que não está no gabarito: {sorted(matched - set(expected))}")
    return {
        "expected": len(expected),
        "found": len(matched),
        "missed": sorted(set(expected) - matched),
        "valid": kinds["valid"],
        "wrong": kinds["wrong"],
        "unproven": kinds["unproven"],
        # Duas correspondências ao mesmo defeito na mesma execução também são repetição.
        "duplicates": kinds["duplicate"] + kinds["match"] - len(matched),
    }


def totals(scores: list[dict]) -> dict:
    """Soma as execuções antes de dividir. Sem denominador, a métrica é nula, e não zero nem um."""
    added = {
        key: sum(s[key] for s in scores) for key in ("expected", "found", "valid", "wrong", "unproven", "duplicates")
    }
    right = added["found"] + added["valid"]
    reported = right + added["wrong"] + added["unproven"]
    precision = right / reported if reported else None
    strict = added["found"] / reported if reported else None
    recall = added["found"] / added["expected"] if added["expected"] else None
    return {
        **added,
        "precision": precision,
        "strict_precision": strict,
        "recall": recall,
        "f1": _harmonic(precision, recall),
    }


def _harmonic(a: float | None, b: float | None) -> float | None:
    if a is None or b is None:
        return None
    return 2 * a * b / (a + b) if a + b else 0.0


def audit(folder: Path, transcripts: list[Path], allowed: tuple[Path, ...] = ()) -> dict:
    """O que os agentes de uma execução abriram, e o consumo deles, lido das transcrições do Claude Code.

    É uma conferência **depois do fato**, e não um isolamento. `contained` exige que cada chamada seja legível e fique
    dentro da pasta; um comando de terminal nunca é, porque o texto dele não diz tudo o que ele abre.
    """
    outside, unproven, tools, moments = set(), set(), Counter(), []
    usage: dict[str, dict] = {}
    started, calls = 0, set()
    if not transcripts:
        unproven.add("nenhuma transcrição")
    for transcript in transcripts:
        answered = False
        for line in transcript.read_text(encoding="utf-8").splitlines():
            entry = json.loads(line)
            message = entry.get("message")
            if entry.get("type") != "assistant" or not isinstance(message, dict):
                continue
            answered = True
            # Só as respostas: os anexos do início trazem a hora da sessão que chamou.
            moments.append(datetime.fromisoformat(entry["timestamp"]))
            # A mesma mensagem aparece em várias linhas, com o consumo repetido.
            usage[f"{transcript.stem}:{message.get('id')}"] = message.get("usage") or {}
            for part in message.get("content") or []:
                if isinstance(part, dict) and part.get("type") == "tool_use" and part.get("id") not in calls:
                    calls.add(part["id"])
                    tools[part["name"]] += 1
                    started += part["name"] in ("Agent", "Task")
                    given = part.get("input") or {}
                    seen = [contain.judge(root, part["name"], given, entry.get("cwd")) for root in (folder, *allowed)]
                    states = {state for state, _ in seen}
                    if contain.INSIDE not in states:
                        (outside if states == {contain.OUTSIDE} else unproven).add(seen[0][1])
        if not answered:
            unproven.add(f"{transcript.stem}: transcrição sem respostas")
    if transcripts and started > len(transcripts) - 1:
        unproven.add(f"{started} subagentes chamados, e {len(transcripts) - 1} transcrições deles")
    unproven.update(f"atalho na pasta: {name}" for name in contain.links(folder))
    total = Counter()
    for used in usage.values():
        for key in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
            total[key] += used.get(key) or 0
    return {
        "agents": len(transcripts),
        "tools": dict(tools),
        "isolation": "violated" if outside else "unproven" if unproven else "contained",
        "outside": sorted(outside),
        "unproven": sorted(unproven),
        "tokens": dict(total),
        "seconds": round((max(moments) - min(moments)).total_seconds()) if moments else None,
    }
