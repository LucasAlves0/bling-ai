"""Fatos de uma entrega que não exigem raciocínio: CI, migrações, dívidas e alterações no repositório."""

import hashlib
import re
from pathlib import Path

from tools.teseu import chain
from tools.teseu.shell import SHA, Unavailable, commit, file_at, files_at, gh_json, git

# Os quatro trabalhos de .github/workflows/tests.yml. `config` confere se os nomes ainda existem lá.
REQUIRED_JOBS = (
    "API (lint, testes e cobertura)",
    "Interface (lint, testes e cobertura)",
    "Experimento do PDV (testes e cobertura)",
    "Vulnerabilidades conhecidas",
)
MIGRATIONS = "app/database/migrations/versions"
DEBTS = "docs/TECHNICAL_DEBT.md"


def ci(repo: Path, sha: str, required=REQUIRED_JOBS) -> dict:
    """O CI do SHA exato. Falta de resposta é `unavailable`, e um trabalho que não rodou é `missing`."""
    if not SHA.fullmatch(sha):
        raise Unavailable("o CI é conferido por um SHA completo")
    try:
        found = gh_json(repo, "api", f"repos/{{owner}}/{{repo}}/commits/{sha}/check-runs?per_page=100")["check_runs"]
    except (Unavailable, KeyError, TypeError) as error:
        return {"sha": sha, "state": "unavailable", "jobs": {}, "detail": str(error)}
    jobs = {}
    for job in required:
        # O mais recente: rodar de novo cria outro registro com o mesmo nome.
        runs = sorted((r for r in found if r["name"] == job), key=lambda r: r["id"])
        if not runs:
            jobs[job] = "missing"
        else:
            jobs[job] = runs[-1]["conclusion"] if runs[-1]["status"] == "completed" else "pending"
    states = set(jobs.values())
    if states == {"success"}:
        state = "success"
    elif states - {"success", "pending", "missing"}:
        state = "failure"
    else:
        state = "missing" if "missing" in states else "pending"
    return {"sha": sha, "state": state, "jobs": jobs, "detail": ""}


def migrations(repo: Path, base: str, head: str) -> dict:
    """Uma cadeia só, sem buracos, e nenhuma migração publicada editada (AGENTS.md, seção 3)."""
    listed = [n for n in git(repo, "ls-tree", "-r", "-z", "--name-only", head, f"{MIGRATIONS}/").split("\0") if n]
    texts, problems = {}, []
    for name, content in (files_at(repo, head, f"{MIGRATIONS}/") if listed else {}).items():
        try:
            texts[name] = content.decode("utf-8")
        except UnicodeDecodeError:
            problems.append(f"{name}: não está em UTF-8")
    # O Git pode deixar um arquivo de fora da cópia (`export-ignore`). O que não foi lido não está certo.
    said = {text.split(": ")[0] for text in problems}
    problems += [f"{name}: não foi possível ler" for name in listed if name not in texts and name not in said]
    broken, tip = chain.problems(texts, MIGRATIONS)
    problems += broken
    added = []
    changes = git(repo, "diff", "-z", "--name-status", "--no-renames", base, head, "--", f"{MIGRATIONS}/").split("\0")
    for status, name in zip(changes[::2], changes[1::2], strict=False):
        if status == "A":
            added.append(name)
        else:
            problems.append(f"{name}: migração publicada {'apagada' if status == 'D' else 'editada'}")
    return {"ok": not problems, "tip": None if problems else tip, "added": added, "problems": problems}


def debts(repo: Path, sha: str, wanted: list[str]) -> dict[str, dict]:
    """O estado de cada dívida no commit revisado. Ausente não é resolvida: a prova precisa ser mostrada."""
    text = file_at(repo, sha, DEBTS)
    if text is None:
        return {name: {"state": "unknown", "detail": f"{DEBTS} não existe neste commit"} for name in wanted}
    rows = {}
    for line in text.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if re.fullmatch(r"DT-\d+", cells[0]):
            rows[cells[0]] = cells
    result = {}
    for name in wanted:
        if name in rows:
            result[name] = {"state": "open", "detail": rows[name][1], "when": rows[name][-1]}
        else:
            result[name] = {"state": "absent", "detail": "não está mais na tabela: peça a evidência da resolução"}
    return result


def state(repo: Path) -> dict:
    """Uma impressão do repositório: commit, branch, arquivos rastreados, não rastreados e referências locais."""
    status = git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    content = hashlib.sha256(git(repo, "diff", "--no-ext-diff", "HEAD").encode())
    root = Path(git(repo, "rev-parse", "--show-toplevel").strip())
    for name in sorted(git(repo, "ls-files", "-z", "--others", "--exclude-standard").split("\0")):
        if name and (root / name).is_file():
            content.update(name.encode() + b"\0" + hashlib.sha256((root / name).read_bytes()).digest())
    branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    return {
        "head": commit(repo, "HEAD"),
        "branch": branch,
        "status": sorted(entry for entry in status.split("\0") if entry),
        "content": content.hexdigest(),
        # Só a própria branch: outra sessão pode mover as dela durante a revisão.
        "ref": git(repo, "rev-parse", f"refs/heads/{branch}").strip() if branch != "HEAD" else None,
    }


def compare(before: dict, after: dict) -> list[str]:
    names = {
        "head": "o commit aberto mudou",
        "branch": "a branch mudou",
        "status": "a lista de arquivos alterados mudou",
        "content": "o conteúdo de arquivos mudou",
        "ref": "a branch passou a apontar para outro commit",
    }
    return [message for key, message in names.items() if before.get(key) != after.get(key)]
