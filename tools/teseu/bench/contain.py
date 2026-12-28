"""Um caminho fica dentro da pasta da execução? Responde sim, não ou não sei, e nunca por comparação de texto.

`inside` exige demonstração; a dúvida é `unknown`, e `outside` é uma saída que o próprio pedido mostra. Isto classifica
o que uma ferramenta pediu para abrir. **Não é uma sandbox:** não impede nada, não vê o que o sistema abriu de fato, e
um atalho criado depois da conferência passa. Quem precisa de isolamento usa um contêiner ou outro usuário.
"""

import json
import os
import re
from fnmatch import fnmatchcase
from pathlib import Path

INSIDE, OUTSIDE, UNKNOWN = "inside", "outside", "unknown"
WINDOWS = os.name == "nt"
# O campo em que cada ferramenta diz o que abre. Sem ele, Grep e Glob partem da pasta da sessão.
_FIELDS = {
    "Read": "file_path", "Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path",
    "NotebookEdit": "notebook_path", "Grep": "path", "Glob": "path", "LS": "path",
}  # fmt: skip
WRITERS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
COMMANDS = {"Bash", "PowerShell"}
# Não abrem arquivos por si. O que um subagente abre está na transcrição dele.
_HARMLESS = {"Agent", "Task", "TodoWrite", "ToolSearch", "SendMessage", "StructuredOutput", "SubagentHandback"}
_NETWORK = {"WebFetch", "WebSearch"}
# Um padrão com mais alternativas do que isto não é conferido.
_MOST = 256
_PATHS = re.compile(r"[A-Za-z]:[\\/][^\s\"'`|;&<>()]+|(?<![\w.])/(?:[a-z]|tmp|home|mnt|etc|usr)/[^\s\"'`|;&<>()]+")
# `..` como parte de um caminho. Em `2025-12-01..2025-12-31` e `cat ...` ele não é.
_ABOVE = re.compile(r"(?<![^\s\"'=(<>])(?:[^\s\"'`|;&<>()=]*[\\/])?\.\.(?:[\\/][^\s\"'`|;&<>()]*)?(?![^\s\"'`|;&<>()])")
_CD = re.compile(r"(?:^|[;&|\n(])\s*(?:cd|pushd|Set-Location)\s+(\"[^\"]+\"|'[^']+'|[^\s;&|)]+)")


def where(root: Path, path: str, cwd: str | Path | None = None) -> str:
    """Resolve `..`, atalhos e junções antes de comparar as partes. Na dúvida, a resposta é que não se sabe."""
    text = str(path)
    if not text.strip() or "\0" in text or text[:1] == "~" or re.search(r"\$|%\w+%", text):
        return UNKNOWN
    drive = re.match(r"[A-Za-z]:", text) or text.startswith("\\\\")
    if WINDOWS:
        text = re.sub(r"^/([A-Za-z])(?=/|$)", r"\1:/", text)  # a forma do Git Bash
        if re.match(r"[A-Za-z]:(?![\\/])", text):
            return UNKNOWN  # `C:x` depende da pasta atual daquela unidade
        if any(re.fullmatch(r"[. ]{2,}", part) and part != ".." for part in re.split(r"[\\/]", text)):
            return UNKNOWN  # o Windows ignora espaços e pontos no fim de um nome: `.. ` pode ser `..`
    elif drive or "\\" in text:
        return UNKNOWN  # um caminho do Windows, lido em outro sistema
    try:
        base = root.resolve(strict=True)
        target = Path(text)
        if not target.is_absolute() and not target.drive and not target.root:
            if cwd is None or where(base, str(cwd), base) == UNKNOWN:
                return UNKNOWN
            target = Path(re.sub(r"^/([A-Za-z])(?=/|$)", r"\1:/", str(cwd)) if WINDOWS else cwd) / target
        # `atalho/../x`: quem simplifica o texto antes volta para a pasta; quem segue o disco sai do outro lado.
        ways = [target] if ".." not in target.parts else [Path(os.path.normpath(target)), _step_by_step(target)]
        inside = {way.resolve().is_relative_to(base) for way in ways}
        return UNKNOWN if len(inside) > 1 else INSIDE if inside == {True} else OUTSIDE
    except (OSError, RuntimeError, ValueError):
        return UNKNOWN


def _step_by_step(target: Path) -> Path:
    current = Path(target.anchor)
    for part in target.relative_to(target.anchor).parts:
        current = current.resolve().parent if part == ".." else current / part
    return current


def links(root: Path) -> list[str]:
    """Os atalhos e as junções dentro da pasta: uma busca recursiva os seguiria para fora sem que o caminho mostre."""
    found = []
    for folder, names, files in os.walk(root, followlinks=False):
        for name in [*names, *files]:
            path = Path(folder) / name
            if path.is_symlink() or path.is_junction():
                found.append(path.relative_to(root).as_posix())
        names[:] = [name for name in names if not (Path(folder) / name).is_junction()]
    return sorted(found)


def spread(root: Path, pattern: str, start: str | Path, several: bool = False) -> str:
    """Até onde um padrão alcança, partindo de `start`. `several`: espaço e vírgula separam padrões, como no Grep."""
    written = pattern.replace("\\", "/") if WINDOWS else pattern
    # Um escape do Windows que formaria `..`, uma variável, e um grupo como `@(..)`: dependem de quem interpreta.
    hidden = ".." in pattern.replace("\\", "") and ".." not in pattern
    if hidden or "\\" in written or re.search(r"[\0$]|%\w+%|[@+?!*]\(|\[[^\]]*/", written):
        return UNKNOWN
    options = _alternatives(written)
    if options is None:
        return UNKNOWN
    if several:
        options = [one for option in options for one in re.split(r"[\s,]+", option) if one]
    return _worst([_reach(root, option, start) for option in options])


def _alternatives(pattern: str) -> list[str] | None:
    """`{a,b}` por extenso, de dentro para fora. Sem par, em sequência (`{1..3}`) ou demais: não se sabe."""
    options = [pattern]
    while any(re.search(r"[{}]", option) for option in options):
        expanded = []
        for option in options:
            group = re.search(r"\{([^{}]*)\}", option)
            if group is None:
                if re.search(r"[{}]", option):
                    return None
                expanded.append(option)
                continue
            choices = group[1].split(",")
            if len(choices) == 1 and ".." in choices[0]:
                return None
            expanded += [option[: group.start()] + choice + option[group.end() :] for choice in choices]
        if len(expanded) > _MOST:
            return None
        options = expanded
    return options


def _reach(root: Path, pattern: str, start: str | Path) -> str:
    """Um padrão sem chaves. A parte fixa, até a última barra antes do curinga, diz de onde a busca parte."""
    parts = pattern.split("/")
    first = next((number for number, part in enumerate(parts) if re.search(r"[*?\[]", part)), None)
    if first is None:
        return where(root, pattern, start) if pattern else INSIDE
    # O nome do curinga não entra: `../r1*` não é `../r1`, e também alcança a pasta vizinha.
    folder = "/".join(parts[:first]) + "/" if first else ""
    states = [where(root, folder, start) if folder else INSIDE]
    if any(_may_go_up(part) or WINDOWS and ":" in part for part in parts[first:]):
        states.append(UNKNOWN)
    if states == [INSIDE] and _leaves(root, Path(_native(start)) / _native(folder)):
        states.append(UNKNOWN)
    return _worst(states)


def _may_go_up(part: str) -> bool:
    """Depois de um curinga, `..` parte de uma pasta que ninguém conhece. E um padrão como `.*` pode valer por `..`."""
    if re.fullmatch(r"[. ]*\.[. ]*", part):
        return part != "."  # o Windows ignora espaços e pontos no fim: `.. ` é `..`
    dotted = part[:1] in (".", "[") or part[:1] == "?" and "." in part
    # Um `*` no começo não encontra um nome que começa com ponto, e nenhuma busca devolve a pasta de cima.
    return dotted and re.search(r"[*?\[]", part) is not None and fnmatchcase("..", part.replace("[^", "[!"))


def _leaves(root: Path, folder: Path) -> bool:
    """Há um atalho para fora no caminho da busca? Se ela o segue ou não, depende da ferramenta."""
    return any(where(root, str(folder / name)) != INSIDE for name in links(folder))


def _native(path: str | Path) -> str:
    return re.sub(r"^/([A-Za-z])(?=/|$)", r"\1:/", str(path)) if WINDOWS else str(path)


def _worst(states: list[str]) -> str:
    return OUTSIDE if OUTSIDE in states else UNKNOWN if UNKNOWN in states else INSIDE


def judge(root: Path, tool: str, given: dict, cwd: str | None) -> tuple[str, str]:
    """Uma chamada de ferramenta: onde ela mexe, e o que mostrar a quem confere."""
    if tool in _HARMLESS:
        return INSIDE, tool
    if tool in _NETWORK:
        return OUTSIDE, f"{tool}: {json.dumps(given, ensure_ascii=False)[:120]}"
    if tool in COMMANDS:
        return _command(root, str(given.get("command", "")), cwd)
    if tool not in _FIELDS:
        return UNKNOWN, f"{tool}: ferramenta não prevista"
    path = given.get(_FIELDS[tool])
    if path is None:
        if tool not in ("Grep", "Glob", "LS"):
            return UNKNOWN, f"{tool}: sem caminho"
        path = cwd or ""
    states = [where(root, str(path), cwd)]
    # Um padrão também anda: `../outro/**` sai da pasta sem que `path` diga.
    pattern = str(given.get("pattern", "")) if tool == "Glob" else str(given.get("glob") or "")
    if states != [OUTSIDE] and tool in ("Grep", "Glob"):
        start = Path(_native(cwd)) / _native(path) if cwd else Path(_native(path))
        # Sem padrão, o Grep lê a pasta inteira.
        states.append(spread(root, pattern or "**", start, several=tool == "Grep"))
    shown = f"{tool}: {path}" + (f" [{pattern}]" if pattern else "")
    return _worst(states), shown


def _command(root: Path, command: str, cwd: str | None) -> tuple[str, str]:
    """Um comando pode abrir qualquer coisa. O texto prova que saiu, mas nunca prova que ficou."""
    if re.search(r"\bgit\b|\bgh\b|\bcurl\b|\bwget\b|https?://", command):
        return OUTSIDE, command[:120]
    moves = [move.strip("\"'") for move in _CD.findall(command)]
    # Com mais de uma mudança de pasta, não dá para saber de onde um caminho relativo parte.
    start = cwd if not moves else moves[0] if len(moves) == 1 and _CD.match(command) else None
    if moves and start and not Path(start).is_absolute() and not re.match(r"/[A-Za-z]/", start):
        start = str(Path(cwd) / start) if cwd else None
    for path in sorted({*_PATHS.findall(command), *_ABOVE.findall(command)}):
        if where(root, path, start) == OUTSIDE:
            return OUTSIDE, path
    return UNKNOWN, command[:120]
