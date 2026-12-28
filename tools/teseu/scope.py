"""O escopo de uma revisão: SHAs provados, arquivos, risco, especialistas e documentos."""

import io
import re
import tarfile
from pathlib import Path

from tools.teseu import risk
from tools.teseu.shell import Unavailable, commit, gh_json, git, is_ancestor, run

# "Closes #1" fecha a Issue no merge, e o projeto só a fecha depois do aceite.
_CLOSES = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+(?:[\w./-]+)?#(\d+)", re.IGNORECASE)


class Unclear(Exception):
    """O escopo não foi provado. A revisão para aqui, e a mensagem diz o que falta."""


def resolve(repo: Path, *, mode="standard", base=None, head=None, pulls=(), issues=()) -> dict:
    if mode not in risk.MODES:
        raise Unclear(f"modo desconhecido: {mode!r}; use quick, standard ou deep")
    notes: list[str] = []
    details = [pull(repo, number) for number in pulls]
    if details:
        base, head = _from_pulls(repo, details, base, head)
    try:
        head_sha = commit(repo, head or "HEAD")
        if not head:
            notes.append("head não informado: usado o HEAD do worktree")
        if base is None:
            base = _default_base(repo, head_sha)
            notes.append(f"base não informada: usado o ponto comum com {base}")
        base_sha = commit(repo, base)
        start = git(repo, "merge-base", base_sha, head_sha).strip()
    except Unavailable as error:
        raise Unclear(f"não foi possível provar o escopo: {error}") from error
    if start != base_sha:
        notes.append("a base andou desde que a branch saiu dela: o diff parte do ponto comum")
    files = changed(repo, start, head_sha)
    if not files:
        raise Unclear("nenhum arquivo mudou entre a base e o head")
    checked_out = commit(repo, "HEAD") == head_sha
    dirty = bool(git(repo, "status", "--porcelain").strip())
    if not checked_out:
        notes.append("o head não é o commit aberto neste worktree: leia os arquivos na cópia de `--export`")
    elif dirty:
        notes.append(
            "há alterações sem commit: elas ficam fora da revisão, e os arquivos abertos podem diferir do head"
        )
    found = plan(repo, start, head_sha, mode)
    lines = found["changed_lines"]
    if lines > risk.LARGE_DIFF:
        notes.append(f"diff grande ({lines} linhas): divida por assunto, em `groups`, e declare o que não foi lido")
    order = risk.MODES.index
    if order(mode) < order(found["recommended_mode"]):
        notes.append(f"o risco pede `{found['recommended_mode']}`: em `{mode}`, o parecer não pode ser favorável")
    return {
        "base_sha": base_sha,
        "merge_base": start,
        "head_sha": head_sha,
        "head_is_checked_out": checked_out,
        "dirty": dirty,
        "prs": [item["number"] for item in details],
        "issues": sorted({*issues}),
        "files": files,
        **found,
        "groups": risk.groups(files),
        "documents": risk.documents(files),
        "gates": gates(files),
        "notes": notes,
    }


def changed(repo: Path, start: str, head_sha: str) -> list[str]:
    # Sem detectar renomeações: um arquivo que sai de `app/access` continua sendo uma mudança em `app/access`.
    return [n for n in git(repo, "diff", "-z", "--no-renames", "--name-only", start, head_sha).split("\0") if n]


def plan(repo: Path, start: str, head_sha: str, mode: str) -> dict:
    """O risco, o modo e os especialistas de um intervalo. O gate e o validador refazem esta conta."""
    files = changed(repo, start, head_sha)
    diff = git(repo, "diff", "--no-color", "--no-ext-diff", "--no-renames", start, head_sha)
    triage = risk.classify(files, diff)
    lines = sum(1 for line in diff.splitlines() if line[:1] in "+-" and line[:3] not in ("+++", "---"))
    chosen = risk.choose(triage, mode)
    return {
        "mode": mode,
        "changed_lines": lines,
        "risk": {"level": triage.level, "scores": triage.scores, "topics": triage.topics, "signals": triage.signals},
        "recommended_mode": risk.recommend(triage, lines),
        "required": risk.required(triage, mode),
        "optional": risk.optional(triage, mode),
        "specialists": chosen,
        "agents": [risk.AGENTS[name] for name in chosen],
        "why": {name: triage.why.get(name, ["cobertura de testes do modo deep"]) for name in chosen},
        "parts": risk.parts(files, diff, chosen),
    }


def pull(repo: Path, number: int) -> dict:
    # Pela API, e não por `gh pr view`: os campos dele mudam com a versão instalada.
    try:
        found = gh_json(repo, "api", f"repos/{{owner}}/{{repo}}/pulls/{int(number)}")
        return {
            "number": found["number"],
            "state": found["state"],
            "draft": found["draft"],
            "base": found["base"]["ref"],
            "base_sha": found["base"]["sha"],
            "head": found["head"]["ref"],
            "head_sha": found["head"]["sha"],
            "closes": sorted({int(issue) for issue in _CLOSES.findall(found["body"] or "")}),
        }
    except (Unavailable, KeyError, TypeError, ValueError) as error:
        raise Unclear(f"não foi possível ler o PR {number}: {error}") from error


def gates(files: list[str]) -> list[str]:
    """Os gates que a entrega toca. O estado de cada um é lido no commit revisado, em `gate`."""
    found = ["DT-27"]  # vale para qualquer entrega: nenhuma libera dados reais sem o backup externo
    if any(name.startswith(("app/attachments/", "app/routers/attachments")) for name in files):
        found.append("DT-52")
    if any(name.startswith(("app/assistant/", "app/routers/conversations", "app/database/engine")) for name in files):
        found.append("DT-54")
    if any(name.startswith(("app/assistant/", "app/routers/chat", "app/chat_model")) for name in files):
        found.append("DT-55")
    return found


def export(repo: Path, resolved: dict, target: Path) -> dict:
    """Uma cópia do head, sem histórico, e o diff ao lado: inteiro, e só com a parte de cada especialista."""
    target.mkdir(parents=True, exist_ok=False)
    tree = target / "head"
    extract(repo, resolved["head_sha"], tree)
    diff = git(
        repo, "diff", "--no-color", "--no-ext-diff", "--no-renames", resolved["merge_base"], resolved["head_sha"]
    )
    (target / "change.diff").write_text(diff, encoding="utf-8", newline="\n")
    texts, diffs = risk.by_file(diff), {}
    for name, files in resolved["parts"].items():
        # Quem recebe tudo lê o diff inteiro: uma cópia igual só confundiria.
        if files and len(files) < len(resolved["files"]):
            diffs[name] = str(target / f"{name}.diff")
            text = "".join(texts.get(path, f"(sem texto no diff: {path})\n") for path in files)
            Path(diffs[name]).write_text(text, encoding="utf-8", newline="\n")
    return {"tree": str(tree), "diff": str(target / "change.diff"), "parts": diffs}


def extract(repo: Path, sha: str, target: Path) -> None:
    archive = target.with_suffix(".tar")
    run(["git", "-c", "core.autocrlf=false", "archive", "--format=tar", f"--output={archive}", sha], repo)
    try:
        with tarfile.open(fileobj=io.BytesIO(archive.read_bytes())) as packed:
            packed.extractall(target, filter="data")
    finally:
        archive.unlink()


def _from_pulls(repo, details, base, head):
    """Um PR, ou uma pilha em ordem: cada um parte da branch do anterior."""
    for older, newer in zip(details, details[1:], strict=False):
        if newer["base"] != older["head"]:
            raise Unclear(f"o PR {newer['number']} não parte do {older['number']}: informe a pilha na ordem")
    first, last = details[0], details[-1]
    for given, found, name in ((base, first["base_sha"], "base"), (head, last["head_sha"], "head")):
        if given:
            try:
                same = commit(repo, given) == found
            except Unavailable as error:
                raise Unclear(str(error)) from error
            if not same:
                raise Unclear(f"{name} informado difere do PR: {given} e {found}")
    for sha in (first["base_sha"], last["head_sha"]):
        try:
            commit(repo, sha)
        except Unavailable as error:
            raise Unclear(f"o commit {sha} do PR não está neste repositório; rode `git fetch`") from error
    return first["base_sha"], last["head_sha"]


def _default_base(repo: Path, head_sha: str) -> str:
    for name in ("origin/main", "main"):
        try:
            found = commit(repo, name)
        except Unavailable:
            continue
        if found != head_sha and not is_ancestor(repo, head_sha, found):
            return name
    raise Unclear("sem base: informe `--base` ou `--pr`")
