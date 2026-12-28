"""Um caminho fica dentro da pasta da execução? Responde sim, não ou não sei, e nunca por comparação de texto."""

import json
import os
import re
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
    elif drive or "\\" in text:
        return UNKNOWN  # um caminho do Windows, lido em outro sistema
    try:
        base = root.resolve(strict=True)
        target = Path(text)
        if not target.is_absolute() and not target.drive and not target.root:
            if cwd is None or where(base, str(cwd), base) == UNKNOWN:
                return UNKNOWN
            target = Path(re.sub(r"^/([A-Za-z])(?=/|$)", r"\1:/", str(cwd)) if WINDOWS else cwd) / target
        return INSIDE if target.resolve().is_relative_to(base) else OUTSIDE
    except (OSError, RuntimeError, ValueError):
        return UNKNOWN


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
    fixed = re.split(r"[*?\[{]", pattern, maxsplit=1)[0]
    if fixed and (".." in pattern or Path(fixed).is_absolute() or re.match(r"[A-Za-z]:|[/\\~$]", fixed)):
        start = Path(str(path)) if Path(str(path)).is_absolute() or cwd is None else Path(cwd) / str(path)
        states.append(where(root, fixed, start))
        if ".." in pattern[len(fixed) :]:
            states.append(UNKNOWN)
    shown = f"{tool}: {path}" + (f" [{pattern}]" if pattern else "")
    return OUTSIDE if OUTSIDE in states else UNKNOWN if UNKNOWN in states else INSIDE, shown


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
