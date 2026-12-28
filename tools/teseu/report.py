"""O relatório de revisão: formato, cobertura, evidência conferida no commit, consolidação e coerência do parecer."""

import copy
import re
from collections.abc import Callable
from pathlib import Path

from tools.teseu import risk, scope
from tools.teseu.shell import SHA, commit, file_at, git

SEVERITIES = ("critical", "high", "medium", "low")
CONFIDENCES = ("high", "medium", "low")
STATUSES = ("reproduced", "confirmed", "hypothesis")
VERDICTS = ("favorable", "favorable_with_reservations", "blocked", "insufficient_evidence")
REVIEWS = risk.MODES
# Como um especialista terminou. Só `completed` conta como revisão.
STATES = ("completed", "failed", "timeout", "unavailable", "no_evidence", "not_run")
LABELS = {
    "completed": "concluiu",
    "failed": "falhou",
    "timeout": "não respondeu a tempo",
    "unavailable": "indisponível",
    "no_evidence": "respondeu sem evidência",
    "not_run": "não foi chamado",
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


def validate(report, repo: Path | None = None) -> list[str]:
    """Os problemas do relatório. Com `repo`, as citações e a cobertura são conferidas no intervalo revisado.

    Quem não consegue consultar o repositório recebe `Unavailable`: não saber é diferente de estar errado.
    """
    problems = _shape(report)
    if problems:
        return problems  # sem a forma certa, o resto da leitura não quer dizer nada
    identity = report["identification"]
    for key in ("base_sha", "head_sha"):
        if not SHA.fullmatch(str(identity.get(key, ""))):
            problems.append(f"identification.{key}: precisa ser um SHA completo")
    mode = identity.get("mode")
    if mode not in REVIEWS and mode != "release-gate":
        problems.append("identification.mode: desconhecido")
    if not identity.get("repository"):
        problems.append("identification.repository: ausente")
    for key in ("prs", "issues"):
        if not isinstance(identity.get(key), list):
            problems.append(f"identification.{key}: precisa ser uma lista, mesmo vazia")
    uncovered = _coverage(report["coverage"], mode)
    problems += uncovered
    read = None
    if repo and not problems:
        head = commit(repo, identity["head_sha"])
        plan = planned(report, repo)
        problems += _planned(report, plan)
        read = lambda path: file_at(repo, head, path)  # noqa: E731
    else:
        plan = None
    seen = set()
    for finding in all_findings(report):
        name = str(finding.get("id") or "(sem id)")
        if not re.fullmatch(r"[A-Z]{1,5}-\d{2,3}", name) or name in seen:
            problems.append(f"{name}: identificador ausente, repetido ou fora do formato XXX-01")
        seen.add(name)
        problems += [f"{name}: {text}" for text in _finding(finding)]
        if read:
            problems += [f"{name}: {text}" for text in citations(read, finding)]
    for finding in report["findings"]:
        problems += [f"{finding.get('id')}: {text}" for text in _consolidated(finding)]
    validation = report["validation"]
    problems += [f"validation.{k}: precisa ser uma lista" for k in _LISTS if not isinstance(validation.get(k), list)]
    if not validation.get("ci"):
        problems.append("validation.ci: ausente; escreva `não consultado` se for o caso")
    # Sem saber quem atuou, não há como dizer que parecer a cobertura sustenta.
    return problems if uncovered else problems + _verdict(report, plan)


def _shape(report) -> list[str]:
    """Os tipos. Um relatório malformado é recusado com uma mensagem, e nunca com uma exceção."""
    if not isinstance(report, dict):
        return ["o relatório precisa ser um objeto JSON"]
    problems = [
        f"{key}: ausente ou não é um objeto"
        for key in ("identification", "coverage", "validation", "verdict")
        if not isinstance(report.get(key), dict)
    ]
    findings = report.get("findings")
    if not isinstance(findings, list):
        return [*problems, "findings: precisa ser uma lista, mesmo vazia"]
    for position, finding in enumerate(findings):
        problems += _shape_of(finding, f"findings[{position}]")
        merged = finding.get("consolidated", []) if isinstance(finding, dict) else []
        if not isinstance(merged, list):
            problems.append(f"findings[{position}].consolidated: precisa ser uma lista")
            continue
        for number, item in enumerate(merged):
            name = f"findings[{position}].consolidated[{number}]"
            original = item.get("finding") if isinstance(item, dict) else None
            problems += _shape_of(original, f"{name}.finding")
            if isinstance(original, dict) and "consolidated" in original:
                problems.append(f"{name}: um achado consolidado não contém outros")
    return problems


def _shape_of(finding, name: str) -> list[str]:
    if not isinstance(finding, dict):
        return [f"{name}: precisa ser um objeto"]
    places = finding.get("locations")
    if places is not None and (not isinstance(places, list) or not all(isinstance(one, dict) for one in places)):
        return [f"{name}.locations: precisa ser uma lista de objetos"]
    return []


def _coverage(coverage: dict, mode) -> list[str]:
    """Quem atuou, com que resultado e o que leu. Texto livre em `limitations` não substitui isto (Issue 166)."""
    problems = []
    listed = coverage.get("specialists")
    for key in ("read", "not_read"):
        if not _names(coverage.get(key)):
            problems.append(f"coverage.{key}: precisa ser uma lista de arquivos, mesmo vazia")
    if not isinstance(listed, list) or not all(isinstance(one, dict) for one in listed):
        return [*problems, "coverage.specialists: precisa ser uma lista de objetos, mesmo vazia"]
    seen = set()
    for item in listed:
        name = str(item.get("name"))
        if name not in risk.SPECIALISTS or name in seen:
            problems.append(f"coverage: especialista desconhecido ou repetido: {name}")
        seen.add(name)
        if not isinstance(item.get("required"), bool):
            problems.append(f"coverage.{name}.required: precisa ser true ou false")
        if item.get("state") not in STATES:
            problems.append(f"coverage.{name}.state: use {', '.join(STATES)}")
        elif item["state"] == "completed":
            if not _names(item.get("read")) or not item["read"]:
                problems.append(f"coverage.{name}: concluído sem dizer o que leu; use `no_evidence`")
            if mode == "quick":
                problems.append(f"coverage.{name}: o modo quick não chama especialistas")
        elif not str(item.get("detail") or "").strip():
            problems.append(f"coverage.{name}.detail: diga o que aconteceu")
    return problems


def _names(value) -> bool:
    return isinstance(value, list) and all(isinstance(one, str) and one.strip() for one in value)


def planned(report: dict, repo: Path) -> dict | None:
    """O que a triagem exige para este intervalo e este modo, calculado de novo, e não lido do relatório."""
    identity = report["identification"]
    if identity["mode"] not in REVIEWS:
        return None
    head = commit(repo, identity["head_sha"])
    start = git(repo, "merge-base", commit(repo, identity["base_sha"]), head).strip()
    return {**scope.plan(repo, start, head, identity["mode"]), "files": scope.changed(repo, start, head)}


def _planned(report: dict, plan: dict | None) -> list[str]:
    if plan is None:
        return []
    coverage = report["coverage"]
    declared = {item["name"] for item in coverage["specialists"] if item["required"]}
    problems = [
        f"coverage: a triagem exige `{name}`, e o relatório não o traz como obrigatório"
        for name in plan["required"]
        if name not in declared
    ]
    if not plan["files"]:
        problems.append("nenhum arquivo mudou entre a base e o head")
    said = [*coverage["read"], *coverage["not_read"]]
    said += [name for item in coverage["specialists"] if item["state"] == "completed" for name in item["read"]]
    # Uma pasta vale pelo que está dentro dela, se terminar com barra.
    folders = tuple(name for name in said if name.endswith("/"))
    silent = [name for name in plan["files"] if name not in said and not (folders and name.startswith(folders))]
    if silent:
        more = f" e mais {len(silent) - 5}" if len(silent) > 5 else ""
        problems.append(f"coverage: não diz se foram lidos: {', '.join(silent[:5])}{more}")
    return problems


def all_findings(report: dict) -> list[dict]:
    """Os achados e os que foram consolidados neles. Juntar dois nunca muda o que o parecer precisa considerar."""
    found = []
    for finding in report.get("findings") or []:
        found.append(finding)
        found += [item["finding"] for item in finding.get("consolidated") or []]
    return found


def _consolidated(finding: dict) -> list[str]:
    return [
        f"consolidou {item['finding'].get('id')} sem `{key}`"
        for item in finding.get("consolidated") or []
        for key in ("reason", "confirmed_by")
        if not str(item.get(key) or "").strip()
    ]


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
        path, line, quote = str(place.get("file") or ""), place.get("line"), str(place.get("quote") or "").strip()
        # Um caminho que sai do repositório não chega ao Git nem ao disco.
        if not path or re.search(r"^[/~:-]|[\\:*?\0]|(^|/)\.\.?(/|$)", path):
            problems.append(f"{path or '(sem arquivo)'} não é um caminho dentro do repositório")
            continue
        text = read(path)
        if text is None:
            problems.append(f"{path} não existe no código revisado")
            continue
        lines = text.splitlines()
        if not isinstance(line, int) or isinstance(line, bool) or not 1 <= line <= len(lines):
            problems.append(f"{path}:{line} fica fora do arquivo, que tem {len(lines)} linhas")
        elif not quote:
            problems.append(f"{path}:{line} sem o trecho citado")
        elif _flat(quote) not in _flat("\n".join(lines[max(0, line - 1 - _NEAR) : line + _NEAR + quote.count("\n")])):
            problems.append(f"{path}:{line} não contém o trecho citado")
    return problems


def _verdict(report: dict, plan: dict | None) -> list[str]:
    verdict = report["verdict"]
    state = verdict.get("state")
    if state not in VERDICTS or not str(verdict.get("reason") or "").strip():
        return ["verdict: use um dos quatro estados e explique o motivo"]
    worst = strongest(report, plan)
    if state in (worst, "insufficient_evidence"):
        return []
    if state == "blocked" and any(f.get("severity") in ("critical", "high") for f in all_findings(report)):
        return []
    if worst == "favorable" and state == "favorable_with_reservations":
        return []
    return [f"verdict: `{state}` não combina com os achados e a cobertura, que levam a `{worst}`"]


def strongest(report: dict, plan: dict | None = None) -> str:
    """O parecer que os achados e a cobertura sustentam. Quem escreve pode ser mais cauteloso, nunca mais favorável."""
    findings = all_findings(report)
    serious = [f for f in findings if f.get("severity") in ("critical", "high")]
    if any(f.get("status") != "hypothesis" for f in serious):
        return "blocked"
    if missing(report, plan):
        return "insufficient_evidence"
    coverage, validation = report["coverage"], report["validation"]
    # Um opcional que foi chamado e não respondeu também deixa uma pergunta aberta.
    silent = any(item["state"] not in ("completed", "not_run") for item in coverage["specialists"])
    shallow = plan and risk.MODES.index(plan["mode"]) < risk.MODES.index(plan["recommended_mode"])
    reserved = (
        serious or silent or shallow or coverage["not_read"] or any(f.get("severity") == "medium" for f in findings)
    )
    # O gate sempre deixa dívidas e o aceite para pessoas: o melhor parecer dele é com ressalvas.
    reserved = reserved or report["identification"].get("mode") == "release-gate"
    if reserved or validation.get("residual_risks") or validation.get("tests_not_run"):
        return "favorable_with_reservations"
    return "favorable"


def missing(report: dict, plan: dict | None = None) -> list[str]:
    """Os especialistas obrigatórios que não entregaram uma revisão com evidência."""
    listed = report["coverage"]["specialists"]
    done = {item["name"] for item in listed if item["state"] == "completed"}
    wanted = {item["name"] for item in listed if item["required"]} | set(plan["required"] if plan else ())
    return [name for name in risk.SPECIALISTS if name in wanted - done]


def merge(sources: dict[str, list[dict]], decisions: list[dict] = ()) -> dict:
    """Reúne os achados de vários revisores sem descartar nenhum, e aponta os que podem ser o mesmo defeito.

    Linhas próximas e palavras parecidas não provam a mesma causa: só uma decisão escrita consolida (Issue 168).
    """
    findings: list[dict] = []
    used: set[str] = set()
    for source, given in sources.items():
        for finding in given:
            original = str(finding.get("id") or "")
            # Dois revisores podem usar o mesmo número. O segundo ganha outro, e `origin` guarda o que ele escreveu.
            name = original if original not in used else _free(original, used)
            used.add(name)
            findings.append({**copy.deepcopy(finding), "id": name, "origin": {"source": source, "id": original}})
    known = {finding["id"]: finding for finding in findings}
    absorbed = _confirm(known, decisions)
    findings = sorted((f for f in findings if f["id"] not in absorbed), key=_rank)
    return {"findings": findings, "possible_duplicates": _suggest(findings)}


def _free(name: str, used: set[str]) -> str:
    prefix = name.rsplit("-", 1)[0] or "X"
    return next(one for one in (f"{prefix}-{number:02d}" for number in range(1, 1000)) if one not in used)


def _confirm(known: dict[str, dict], decisions: list[dict]) -> set[str]:
    absorbed: set[str] = set()
    keepers = [str(one.get("keep")) for one in decisions]
    for decision in decisions:
        keep, others = str(decision.get("keep")), decision.get("merge")
        if not isinstance(others, list) or not others:
            raise ValueError(f"a decisão sobre {keep} não diz o que juntar")
        for key in ("reason", "confirmed_by"):
            if not str(decision.get(key) or "").strip():
                raise ValueError(f"a decisão sobre {keep} não tem `{key}`")
        for name in others:
            if keep not in known or name not in known:
                raise ValueError(f"a decisão cita um achado que não existe: {keep}, {name}")
            if name in keepers or name in absorbed or name == keep:
                raise ValueError(f"{name} aparece em mais de uma decisão")
            absorbed.add(name)
            known[keep].setdefault("consolidated", []).append(
                {"finding": known[name], "reason": decision["reason"], "confirmed_by": decision["confirmed_by"]}
            )
    return absorbed


def _suggest(findings: list[dict]) -> list[dict]:
    """Os pares que alguém deveria comparar, com o que os aproximou. É um convite a ler, e não uma conclusão."""
    pairs = []
    for index, first in enumerate(findings):
        for second in findings[index + 1 :]:
            shared, alike = sorted(_files(first) & _files(second)), _alike(first, second)
            if alike < (0.2 if shared else 0.5):
                continue
            apart = [
                abs(a["line"] - b["line"])
                for a in first.get("locations") or []
                for b in second.get("locations") or []
                if a.get("file") == b.get("file") and isinstance(a.get("line"), int) and isinstance(b.get("line"), int)
            ]
            pairs.append(
                {
                    "ids": [first["id"], second["id"]],
                    "same_files": shared,
                    "lines_apart": min(apart) if apart else None,
                    "similar_words": round(alike, 2),
                }
            )
    return pairs


def _rank(finding: dict) -> tuple:
    return (
        _index(SEVERITIES, finding.get("severity")),
        _index(STATUSES, finding.get("status")),
        _index(CONFIDENCES, finding.get("confidence")),
    )


def _index(options: tuple, value) -> int:
    return options.index(value) if value in options else len(options)


def _files(finding: dict) -> set[str]:
    return {str(place.get("file")) for place in finding.get("locations") or []}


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
    covered = report["coverage"]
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
        "",
        "## Cobertura",
        "",
        *[
            f"- {one['name']} ({'obrigatório' if one['required'] else 'opcional'}): {LABELS[one['state']]}"
            + (f" — {one['detail']}" if one.get("detail") else "")
            for one in covered["specialists"]
        ],
        f"- Não lidos: {_join(covered['not_read'])}",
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
        ]
        for item in finding.get("consolidated") or []:
            other = item["finding"]
            where = ", ".join(f"`{p['file']}:{p['line']}`" for p in other["locations"])
            lines.append(
                f"- **Consolida {other['id']}** ({LABELS[other['severity']].lower()}, {where}): {other['title']}. "
                f"{item['reason']} Confirmado por {item['confirmed_by']}."
            )
        lines.append("")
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
