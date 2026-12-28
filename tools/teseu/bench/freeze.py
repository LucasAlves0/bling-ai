"""O que uma execução recebeu, e com que versões: conferido por hash antes e depois, contra o commit congelado."""

import hashlib
import json
import platform
from pathlib import Path

from tools.teseu.bench import contain
from tools.teseu.shell import SHA, Unavailable, commit, files_at, git

# O que não pode diferir do commit congelado enquanto a avaliação roda.
FROZEN = ("tools/teseu", ".claude/skills", ".claude/agents")
# O que o Claude Code lê sem que ninguém peça. Não é do harness, mas muda o que o revisor recebe.
_PROJECT = ("CLAUDE.md", "AGENTS.md", ".mcp.json", ".claude/settings.json", ".claude/settings.local.json")
_PERSONAL = (".claude/CLAUDE.md", ".claude/settings.json", ".claude/agents", ".claude/skills")
RESULT = "result.json"


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def tree(folder: Path) -> dict[str, str]:
    """Cada arquivo da pasta e o hash dele. Um atalho é recusado: o conteúdo dele fica em outro lugar."""
    shortcuts = contain.links(folder)
    if shortcuts:
        raise Unavailable(f"atalho na pasta: {', '.join(shortcuts[:3])}")
    return {
        path.relative_to(folder).as_posix(): digest(path.read_bytes())
        for path in sorted(folder.rglob("*"))
        if path.is_file() and "__pycache__" not in path.parts
    }


def whole(files: dict[str, str]) -> str:
    """Um hash só para uma árvore inteira."""
    return digest("".join(f"{value}  {name}\n" for name, value in sorted(files.items())).encode())


def compare(expected: dict[str, str], found: dict[str, str], allowed: tuple[str, ...] = ()) -> list[str]:
    problems = [f"{name}: ausente" for name in sorted(expected.keys() - found.keys())]
    problems += [f"{name}: a mais" for name in sorted(found.keys() - expected.keys() - set(allowed))]
    problems += [f"{n}: alterado" for n in sorted(expected.keys() & found.keys()) if expected[n] != found[n]]
    return problems


def at(repo: Path, sha: str, *paths: str) -> dict[str, str]:
    return {name: digest(content) for name, content in files_at(repo, sha, *paths).items()}


def running(repo: Path, sha: str) -> list[str]:
    """O harness, as skills e os subagentes no disco são os do commit? Qualquer diferença recusa a execução."""
    if not SHA.fullmatch(sha):
        raise Unavailable("o congelamento exige um SHA completo")
    commit(repo, sha)
    root = Path(git(repo, "rev-parse", "--show-toplevel").strip())
    if not Path(__file__).resolve().is_relative_to(root.resolve()):
        return ["o harness em execução não é o deste repositório"]
    found = {}
    for name in FROZEN:
        if (root / name).is_dir():
            found.update({f"{name}/{inner}": value for inner, value in tree(root / name).items()})
    return compare(at(repo, sha, *FROZEN), found)


def configuration(repo: Path, home: Path | None = None) -> dict[str, str | None]:
    """O hash do que muda o comportamento sem aparecer no pedido. Só o hash: o conteúdo pode ser pessoal."""
    found: dict[str, str | None] = {}
    for label, root, names in (("projeto", repo, _PROJECT), ("pessoal", home or Path.home(), _PERSONAL)):
        for name in names:
            path = root / name
            if path.is_dir():
                parts = {p.relative_to(path).as_posix(): digest(p.read_bytes()) for p in path.rglob("*") if p.is_file()}
                found[f"{label}:{name}"] = whole(parts)
            else:
                found[f"{label}:{name}"] = digest(path.read_bytes()) if path.is_file() else None
    return found


def record(repo: Path, sha: str, folder: Path, *, model: str, claude_code: str, home=None, **more) -> dict:
    """O registro de uma execução, feito logo depois de montar a pasta."""
    problems = running(repo, sha)
    if problems:
        raise Unavailable(f"o toolkit difere do commit congelado: {'; '.join(problems[:3])}")
    if not model.strip() or not claude_code.strip():
        raise Unavailable("informe o modelo e a versão do Claude Code: sem eles a execução não se repete")
    kept = at(repo, sha, *FROZEN)
    return {
        **more,
        "folder": folder.as_posix(),
        "commit": sha,
        "versions": {
            "harness": whole({n: v for n, v in kept.items() if n.startswith("tools/")}),
            "skills": whole({n: v for n, v in kept.items() if n.startswith(".claude/skills/")}),
            "agents": whole({n: v for n, v in kept.items() if n.startswith(".claude/agents/")}),
            "claude_code": claude_code,
            "model": model,
            "python": platform.python_version(),
        },
        "configuration": configuration(repo, home),
        "files": tree(folder),
    }


def check(repo: Path, saved: dict, sha: str, *, finished: bool, home=None) -> list[str]:
    """Confere de novo, antes de começar e depois de terminar. Só o resultado pode aparecer a mais, e só no fim."""
    if saved.get("commit") != sha:
        return [f"o registro é do commit {str(saved.get('commit'))[:7]}, e não do {sha[:7]}"]
    folder = Path(saved["folder"])
    if not folder.is_dir():
        return ["a pasta da execução não existe mais"]
    problems = [f"toolkit: {text}" for text in running(repo, sha)]
    try:
        found = tree(folder)
    except Unavailable as error:
        return [*problems, str(error)]
    problems += [f"material: {text}" for text in compare(saved["files"], found, (RESULT,) if finished else ())]
    if finished and RESULT not in found:
        problems.append("a execução terminou sem gravar o resultado")
    now = configuration(repo, home)
    problems += [f"configuração: {name} mudou" for name in sorted(now) if now[name] != saved["configuration"].get(name)]
    return problems


def load(path: Path) -> dict:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(found, dict) or not {"commit", "folder", "files", "configuration"} <= found.keys():
            raise ValueError("incompleto")
        return found
    except (OSError, ValueError) as error:
        raise Unavailable(f"registro ilegível: {error}") from error
