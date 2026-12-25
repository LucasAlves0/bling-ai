"""O relatório de revisão: formato, evidência conferida no commit, junção de repetidos e coerência do parecer."""

import re
from collections.abc import Callable
from pathlib import Path

from tools.teseu.shell import SHA, Unavailable, commit, file_at

SEVERITIES = ("critical", "high", "medium", "low")
CONFIDENCES = ("high", "medium", "low")
STATUSES = ("reproduced", "confirmed", "hypothesis")
VERDICTS = ("favorable", "favorable_with_reservations", "blocked", "insufficient_evidence")
LABELS = {
    "critical": "Crítica",
    "high": "Alta",
    "medium": "Média",
    "low": "Baixa",
    "reproduced": "Reproduzido",
    "confirmed": "Confirmado por leitura",
    "hypothesis": "Hipótese",
    "favorable": "Favorável",
    "favorable_with_reservations": "Favorável com ressalvas",
    "blocked": "Bloqueado",
    "insufficient_evidence": "Evidência insuficiente",
}
_TEXTS = ("title", "category", "root_cause", "evidence", "impact", "reproduction", "fix", "regression_test")
_LISTS = ("tests_run", "tests_not_run", "deterministic", "limitations", "residual_risks")
# A linha citada pode ter andado pouco em relação ao trecho; mais do que isso é outra coisa.
_NEAR = 5


def validate(report: dict, repo: Path | None = None) -> list[str]:
    """Os problemas do relatório. Com `repo`, cada citação é conferida no commit revisado."""
    problems: list[str] = []
    identity = report.get("identification") or {}
    for key in ("base_sha", "head_sha"):
        if not SHA.fullmatch(str(identity.get(key, ""))):
            problems.append(f"identification.{key}: precisa ser um SHA completo")
    if identity.get("mode") not in ("quick", "standard", "deep", "release-gate"):
        problems.append("identification.mode: desconhecido")
    if not identity.get("repository"):
        problems.append("identification.repository: ausente")
    for key in ("prs", "issues", "specialists"):
        if not isinstance(identity.get(key), list):
            problems.append(f"identification.{key}: precisa ser uma lista, mesmo vazia")
    findings = report.get("findings")
    if not isinstance(findings, list):
        return [*problems, "findings: precisa ser uma lista, mesmo vazia"]
    seen = set()
    for position, finding in enumerate(findings):
        name = finding.get("id") or f"findings[{position}]"
        if not re.fullmatch(r"[A-Z]{1,5}-\d{2,3}", str(finding.get("id", ""))) or name in seen:
            problems.append(f"{name}: identificador ausente, repetido ou fora do formato XXX-01")
        seen.add(name)
        problems += [f"{name}: {text}" for text in _finding(finding)]
        if repo and SHA.fullmatch(str(identity.get("head_sha", ""))):
            sha = identity["head_sha"]
            problems += [f"{name}: {t}" for t in citations(lambda path, sha=sha: file_at(repo, sha, path), finding)]
    validation = report.get("validation") or {}
    problems += [f"validation.{k}: precisa ser uma lista" for k in _LISTS if not isinstance(validation.get(k), list)]
    if not validation.get("ci"):
        problems.append("validation.ci: ausente; escreva `não consultado` se for o caso")
    return problems + _verdict(report)


def _finding(finding: dict) -> list[str]:
    problems = [f"{key}: ausente" for key in _TEXTS if not str(finding.get(key) or "").strip()]
    for key, allowed in (("severity", SEVERITIES), ("confidence", CONFIDENCES), ("status", STATUSES)):
        if finding.get(key) not in allowed:
            problems.append(f"{key}: use {', '.join(allowed)}")
    if not finding.get("locations"):
        problems.append("locations: sem arquivo e linha")
    if finding.get("status") == "hypothesis" and finding.get("confidence") == "high":
        problems.append("uma hipótese não tem confiança alta")
    return problems


def citations(read: Callable[[str], str | None], finding: dict) -> list[str]:
    """Arquivo, linha e trecho precisam existir no código lido. Pega uma evidência inventada ou de outra versão."""
    problems = []
    for place in finding.get("locations") or []:
        path, line, quote = str(place.get("file", "")), place.get("line"), str(place.get("quote") or "").strip()
        try:
            text = read(path) if path else None
        except Unavailable as error:
            problems.append(f"não foi possível conferir {path}: {error}")
            continue
        if text is None:
            problems.append(f"{path or '(sem arquivo)'} não existe no código revisado")
            continue
        lines = text.splitlines()
        if not isinstance(line, int) or not 1 <= line <= len(lines):
            problems.append(f"{path}:{line} fica fora do arquivo, que tem {len(lines)} linhas")
        elif not quote:
            problems.append(f"{path}:{line} sem o trecho citado")
        elif _flat(quote) not in _flat("\n".join(lines[max(0, line - 1 - _NEAR) : line + _NEAR + quote.count("\n")])):
            problems.append(f"{path}:{line} não contém o trecho citado")
    return problems


def _verdict(report: dict) -> list[str]:
    verdict = report.get("verdict") or {}
    state = verdict.get("state")
    if state not in VERDICTS or not str(verdict.get("reason") or "").strip():
        return ["verdict: use um dos quatro estados e explique o motivo"]
    worst = strongest(report)
    if VERDICTS.index(state) == VERDICTS.index(worst) or state == "insufficient_evidence":
        return []
    if state == "blocked" and any(f.get("severity") in ("critical", "high") for f in report["findings"]):
        return []
    if worst == "favorable" and state == "favorable_with_reservations":
        return []
    return [f"verdict: `{state}` não combina com os achados, que levam a `{worst}`"]


def strongest(report: dict) -> str:
    """O parecer que os achados sustentam. Quem escreve pode ser mais cauteloso, nunca mais favorável."""
    findings = report.get("findings") or []
    serious = [f for f in findings if f.get("severity") in ("critical", "high")]
    if any(f.get("status") != "hypothesis" for f in serious):
        return "blocked"
    validation = report.get("validation") or {}
    reserved = serious or any(f.get("severity") == "medium" for f in findings)
    if reserved or validation.get("residual_risks") or validation.get("tests_not_run"):
        return "favorable_with_reservations"
    return "favorable"


def merge(findings: list[dict]) -> tuple[list[dict], list[list[str]]]:
    """Junta o mesmo defeito relatado por mais de um revisor; os pares parecidos ficam para quem consolida."""
    kept: list[dict] = []
    for finding in sorted(findings, key=_rank):
        twin = next((other for other in kept if _same(other, finding)), None)
        if twin is None:
            kept.append({**finding, "reported_by": sorted(set(finding.get("reported_by") or []))})
            continue
        twin["reported_by"] = sorted({*twin["reported_by"], *(finding.get("reported_by") or [])})
        known = {(p["file"], p["line"]) for p in twin["locations"]}
        twin["locations"] = twin["locations"] + [
            p for p in finding.get("locations") or [] if (p["file"], p["line"]) not in known
        ]
    maybe = []
    for index, first in enumerate(kept):
        maybe += [
            [str(first.get("id")), str(second.get("id"))]
            for second in kept[index + 1 :]
            if _files(first) & _files(second) and _alike(first, second) >= 0.2
        ]
    return kept, maybe


def _rank(finding: dict) -> tuple:
    return (
        _index(SEVERITIES, finding.get("severity")),
        _index(STATUSES, finding.get("status")),
        _index(CONFIDENCES, finding.get("confidence")),
    )


def _index(options: tuple, value) -> int:
    return options.index(value) if value in options else len(options)


def _same(first: dict, second: dict) -> bool:
    close = any(
        a["file"] == b["file"] and abs(a["line"] - b["line"]) <= 12
        for a in first.get("locations") or []
        for b in second.get("locations") or []
    )
    return close and _alike(first, second) >= 0.3


def _files(finding: dict) -> set[str]:
    return {place["file"] for place in finding.get("locations") or []}


def _alike(first: dict, second: dict) -> float:
    a, b = (
        set(re.findall(r"\w{4,}", f"{f.get('title', '')} {f.get('root_cause', '')}".lower())) for f in (first, second)
    )
    return len(a & b) / min(len(a), len(b)) if a and b else 0.0


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def render(report: dict) -> str:
    """O texto em Markdown, no formato da entrega. Conteúdo de terceiros sai sem menções que notifiquem pessoas."""
    who, checked, verdict = report["identification"], report["validation"], report["verdict"]
    lines = [
        "# Revisão técnica do Teseu",
        "",
        "## Identificação",
        "",
        f"- Repositório: {who['repository']}",
        f"- Base: `{who['base_sha']}`",
        f"- Head: `{who['head_sha']}`",
        f"- PRs: {_join(who['prs'])}",
        f"- Issues: {_join(who['issues'])}",
        f"- Modo: {who['mode']}",
        f"- Especialistas: {_join(who['specialists'])}",
        "",
        f"## Achados ({len(report['findings'])})",
        "",
    ]
    for finding in sorted(report["findings"], key=_rank):
        places = ", ".join(f"`{p['file']}:{p['line']}`" for p in finding["locations"])
        level = {"high": "alta", "medium": "média", "low": "baixa"}[finding["confidence"]]
        lines += [
            f"### {finding['id']} — {finding['title']}",
            "",
            f"- **Severidade:** {LABELS[finding['severity']]} · **Confiança:** {level} · "
            f"**Situação:** {LABELS[finding['status']]}" + (" · **Regressão**" if finding.get("regression") else ""),
            f"- **Categoria:** {finding['category']}",
            f"- **Local:** {places}",
            f"- **Causa raiz:** {finding['root_cause']}",
            f"- **Evidência:** {finding['evidence']}",
            f"- **Impacto:** {finding['impact']}",
            f"- **Reprodução:** {finding['reproduction']}",
            f"- **Correção:** {finding['fix']}",
            f"- **Teste de regressão:** {finding['regression_test']}",
            "",
        ]
    titles = ("Testes executados", "Testes não executados", "Verificações determinísticas", "Limitações")
    lines += ["## Validação", "", f"- CI: {checked['ci']}"]
    for title, key in zip((*titles, "Riscos residuais"), _LISTS, strict=True):
        lines.append(f"- {title}: {_join(checked[key], '; ')}")
    lines += [
        "",
        f"## Parecer: {LABELS[verdict['state']]}",
        "",
        verdict["reason"],
        "",
        "Este parecer não autoriza merge, deploy ou ativação, e não substitui a auditoria independente nem o aceite.",
    ]
    return re.sub(r"(?<![\w`/.])@(?=\w)", "@\u200b", "\n".join(lines)) + "\n"


def _join(items: list, by: str = ", ") -> str:
    return by.join(str(item) for item in items) or "nenhum"


def current(repo: Path, report: dict) -> bool:
    """O relatório ainda vale para o commit aberto? Um SHA novo invalida a evidência."""
    return commit(repo, "HEAD") == report["identification"]["head_sha"]
