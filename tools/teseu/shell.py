"""Leitura do Git e do GitHub. Uma falha de ferramenta vira `Unavailable`, nunca um resultado vazio."""

import json
import re
import subprocess
import tarfile
import tempfile
from pathlib import Path

SHA = re.compile(r"[0-9a-f]{40}")
_TIMEOUT = 60


class Unavailable(Exception):
    """A ferramenta não respondeu. Quem chama deve dizer que não sabe, e não que está tudo bem."""


def run(command: list[str], cwd: Path, accept: tuple[int, ...] = (0,)) -> str:
    try:
        # Lista de argumentos, sem shell: um nome de branch ou arquivo nunca vira comando.
        done = subprocess.run(  # noqa: S603
            command, cwd=cwd, capture_output=True, timeout=_TIMEOUT, encoding="utf-8", errors="replace"
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Unavailable(f"{command[0]}: {type(error).__name__}") from error
    if done.returncode not in accept:
        raise Unavailable(f"{' '.join(command[:3])}: {done.stderr.strip()[:300] or done.returncode}")
    return done.stdout


def git(repo: Path, *arguments: str) -> str:
    # Sem travas opcionais: consultar o estado não reescreve o índice de um worktree em uso.
    return run(["git", "--no-optional-locks", "-c", "core.quotepath=false", *arguments], repo)


def gh_json(repo: Path, *arguments: str):
    text = run(["gh", *arguments], repo)
    try:
        return json.loads(text)
    except ValueError as error:
        raise Unavailable("gh: resposta que não é JSON") from error


def commit(repo: Path, name: str) -> str:
    """O SHA completo de um nome. Um nome que começa com `-` seria lido como opção."""
    if not name or name.startswith("-"):
        raise Unavailable(f"referência inválida: {name!r}")
    found = git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{name}^{{commit}}").strip()
    if not SHA.fullmatch(found):
        raise Unavailable(f"referência não encontrada: {name}")
    return found


def is_ancestor(repo: Path, older: str, newer: str) -> bool:
    try:
        git(repo, "merge-base", "--is-ancestor", older, newer)
    except Unavailable:
        # O Git usa a mesma saída para "não é" e para "não sei". Um SHA que existe responde às duas.
        commit(repo, older)
        commit(repo, newer)
        return False
    return True


def file_at(repo: Path, sha: str, path: str) -> str | None:
    """O conteúdo de um arquivo em um commit, ou None se ele não existe nele."""
    if path not in git(repo, "ls-tree", "-z", "--name-only", sha, "--", path).split("\0"):
        return None
    return git(repo, "show", f"{sha}:{path}")


def files_at(repo: Path, sha: str, *paths: str) -> dict[str, bytes]:
    """O conteúdo de várias pastas em um commit, em um processo só. Um atalho é recusado, e não seguido."""
    with tempfile.TemporaryDirectory() as folder:
        archive = Path(folder) / "files.tar"
        # Sem converter o fim de linha: a configuração de uma máquina mudaria o conteúdo.
        run(["git", "-c", "core.autocrlf=false", "archive", f"--output={archive}", sha, "--", *paths], repo)
        found = {}
        with tarfile.open(archive) as packed:
            for item in packed:
                if item.isfile():
                    found[item.name] = packed.extractfile(item).read()
                elif not item.isdir():
                    raise Unavailable(f"{item.name} não é um arquivo comum")
    return found


def grep(repo: Path, sha: str, pattern: str, *paths: str) -> list[tuple[str, str]]:
    """Arquivo e linha de cada ocorrência em um commit, em um processo só. A saída 1 do Git é "não achei"."""
    command = ["git", "--no-optional-locks", "-c", "core.quotepath=false", "grep", "-I", "--no-color", "-z", "-E"]
    text = run([*command, "-e", pattern, sha, "--", *paths], repo, accept=(0, 1))
    found = []
    for line in text.splitlines():
        name, separator, content = line.partition("\0")
        if separator:
            found.append((name.removeprefix(f"{sha}:"), content))
    return found


def outside(repo: Path, target: Path) -> Path:
    """Um destino de escrita, recusado quando fica dentro do repositório revisado."""
    target = target.resolve()
    if target.is_relative_to(Path(git(repo, "rev-parse", "--show-toplevel").strip()).resolve()):
        raise Unavailable("o destino fica dentro do repositório; use uma pasta temporária")
    return target
