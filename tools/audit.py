"""Procura vulnerabilidades conhecidas em todas as dependências fixadas: python -m tools.audit

Só usa a biblioteca padrão, para rodar no ambiente próprio do `pip-audit` (docs/TESTING.md). O `pip-audit` não segue o
`-r` escrito dentro de um arquivo. Por isso cada arquivo é passado a ele, e aqui se confere que todo pino foi lido.
"""

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

FILES = ("requirements.txt", "requirements-dev.txt")
# Avisos sem correção publicada: o pacote, desde quando e por que é aceito. Quando sair uma versão corrigida, ou o aviso
# deixar de valer para a versão fixada, a verificação falha até alguém atualizar o pacote e tirar a linha daqui.
ACCEPTED = {
    "GHSA-rr9w-vmjp-9cg9": ("pillow", "30/12/2026", "a falha é em ImageMath, que o Teseu não importa (issue 233)"),
}
_PIN = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([^\s;]+)")


def _name(text: str) -> str:
    return re.sub(r"[-_.]+", "-", text).lower()


def pins(files: tuple[Path, ...]) -> set[tuple[str, str]]:
    """Os pacotes fixados. Uma linha que não seja um pino, um comentário ou o `-r` de um destes arquivos é recusada."""
    found = set()
    for file in files:
        for line in file.read_text("utf-8-sig").splitlines():
            line = re.split(r"(?:^|\s)#", line)[0].strip()
            if not line or line in {f"-r {one.name}" for one in files}:
                continue
            pin = _PIN.match(line)
            if pin is None:
                raise SystemExit(f"{file.name}: não sei conferir “{line}”. Fixe a versão com ==.")
            found.add((_name(pin[1]), pin[2]))
    return found


def problems(expected: set[tuple[str, str]], dependencies: list[dict[str, Any]]) -> list[str]:
    """O que impede de dizer que nenhuma dependência tem uma vulnerabilidade a resolver."""
    read = {(_name(one["name"]), one.get("version")) for one in dependencies if "skip_reason" not in one}
    found = [f"{name} {version} não foi conferido." for name, version in sorted(expected - read)]
    seen = set()
    for one in dependencies:
        for flaw in one.get("vulns", ()):
            names = {flaw["id"], *flaw.get("aliases", ())}
            known = next((name for name in names if ACCEPTED.get(name, ("",))[0] == _name(one["name"])), None)
            fixed = ", ".join(flaw.get("fix_versions") or ())
            if known:
                seen.add(known)
            if known is None or fixed:
                found.append(
                    f"{one['name']} {one['version']}: {flaw['id']}. Corrigido em: {fixed or 'nenhuma versão'}."
                )
    return found + [
        f"{one} não aparece mais: tire a exceção de tools/audit.py." for one in sorted(ACCEPTED.keys() - seen)
    ]


def main() -> None:
    files = tuple(Path(one) for one in FILES)
    asked = [part for file in FILES for part in ("-r", file)]
    command = [sys.executable, "-m", "pip_audit", *asked, "--no-deps", "--disable-pip", "-f", "json"]
    done = subprocess.run(command, stdout=subprocess.PIPE, encoding="utf-8")  # noqa: S603 (argumentos fixos)
    try:  # termina com 1 quando acha algo, e também quando não consegue consultar
        dependencies = json.loads(done.stdout)["dependencies"]
    except (ValueError, KeyError):
        raise SystemExit("O pip-audit não respondeu. Nada foi conferido.") from None
    expected = pins(files)
    if found := problems(expected, dependencies):
        raise SystemExit("\n".join(found))
    print(f"{len(expected)} dependências conferidas, sem vulnerabilidade a resolver.")
    for flaw, (package, since, why) in ACCEPTED.items():
        print(f"Exceção desde {since}: {flaw}, em {package}: {why}.")


if __name__ == "__main__":
    main()
