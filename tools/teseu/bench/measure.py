"""Depois das execuções: o que cada revisor leu, quanto usou, se as citações existem e as métricas."""

import json
import random
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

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


_PATHS = re.compile(r"[A-Za-z]:[\\/][^\s\"'`|;&<>()]+|(?<![\w.])/(?:c|tmp|home|mnt)/[^\s\"'`|;&<>()]+")


def audit(folder: Path, transcripts: list[Path], allowed: tuple[Path, ...] = ()) -> dict:
    """O que os agentes de uma execução abriram, e o consumo deles, lido das transcrições do Claude Code."""
    outside, tools, agents, moments = set(), Counter(), set(), []
    usage: dict[str, dict] = {}
    roots = [_plain(folder), *(_plain(item) for item in allowed)]
    for transcript in transcripts:
        agents.add(transcript.stem)
        for line in transcript.read_text(encoding="utf-8").splitlines():
            entry = json.loads(line)
            message = entry.get("message")
            if entry.get("type") != "assistant" or not isinstance(message, dict):
                continue
            # Só as respostas: os anexos do início trazem a hora da sessão que chamou.
            moments.append(datetime.fromisoformat(entry["timestamp"]))
            # A mesma mensagem aparece em várias linhas, com o consumo repetido.
            usage[f"{transcript.stem}:{message.get('id')}"] = message.get("usage") or {}
            for part in message.get("content") or []:
                if isinstance(part, dict) and part.get("type") == "tool_use":
                    tools[part["name"]] += 1
                    given = {k: v for k, v in part["input"].items() if k not in ("content", "prompt")}
                    for path in _PATHS.findall(json.dumps(given, ensure_ascii=False).replace("\\\\", "\\")):
                        if not any(_plain(path).startswith(root) for root in roots):
                            outside.add(path)
                    if re.search(r"\bgit\b|\bgh\b|curl|https?://", str(given.get("command", ""))):
                        outside.add(str(given["command"])[:120])
    total = Counter()
    for used in usage.values():
        for key in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
            total[key] += used.get(key) or 0
    return {
        "agents": len(agents),
        "tools": dict(tools),
        "outside": sorted(outside),
        "tokens": dict(total),
        "seconds": round((max(moments) - min(moments)).total_seconds()) if moments else None,
    }


def _plain(path) -> str:
    text = str(path).replace("\\", "/").lower()
    return re.sub(r"^/([a-z])/", r"\1:/", text).rstrip("/")
