"""Refaz app/access/known_passwords.txt a partir do zxcvbn: python -m ops.common_passwords ARQUIVO.whl

O zxcvbn (licença MIT) traz as 30 mil senhas mais usadas, só com a senha: nenhum e-mail, nome ou origem. O arquivo é
baixado por quem atualiza a lista, com `pip download zxcvbn==4.5.0 --no-deps`, e conferido aqui pelo SHA-256
publicado no PyPI. Nada dele é executado: a lista é lida como texto.

Para atualizar, troque VERSION e SHA256 e rode de novo.
"""

import argparse
import ast
import hashlib
import zipfile
from pathlib import Path

from app.access.passwords import KNOWN, MIN_LENGTH, core_of

VERSION = "4.5.0"
SHA256 = "2b6eed621612ce6d65e6e4c7455b966acee87d0280e257956b1f06ccc66bd5ff"
_MIN_CORE = 4  # menos do que isso não sobra uma palavra


def read_wheel(path: Path) -> list[str]:
    if hashlib.sha256(path.read_bytes()).hexdigest() != SHA256:
        raise SystemExit(f"O arquivo não é o zxcvbn {VERSION} publicado no PyPI. Nada foi alterado.")
    with zipfile.ZipFile(path) as wheel:
        tree = ast.parse(wheel.read("zxcvbn/frequency_lists.py").decode("utf-8"))
    for item in ast.walk(tree):
        if isinstance(item, ast.Dict):
            for key, value in zip(item.keys, item.values, strict=True):
                # "a,b,c".split(",")
                if isinstance(key, ast.Constant) and key.value == "passwords" and isinstance(value, ast.Call):
                    return ast.literal_eval(value.func.value).split(",")
    raise SystemExit("A lista mudou de formato nesta versão do zxcvbn. Nada foi alterado.")


def select(passwords: list[str]) -> list[str]:
    """Só o que a política usa: a palavra sem enfeites, ou a senha inteira quando ela já tem o tamanho mínimo."""
    folded = [password.casefold() for password in passwords]
    cores = {core for core in map(core_of, folded) if len(core) >= _MIN_CORE}
    return sorted(cores | {password for password in folded if len(password) >= MIN_LENGTH})


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ops.common_passwords", description="Lista de senhas comuns.")
    parser.add_argument("wheel", type=Path)
    chosen = select(read_wheel(parser.parse_args(arguments).wheel))
    header = (
        f"# Senhas muito usadas, sem enfeites. Gerado por ops/common_passwords.py; não edite à mão.\n"
        f"# Fonte: zxcvbn {VERSION}, https://github.com/dwolfhub/zxcvbn-python\n"
        "# Copyright (c) 2016 Daniel Wolf. Licença MIT, em docs/licenses/zxcvbn.txt\n"
    )
    KNOWN.write_text(header + "\n".join(chosen) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(chosen)} senhas gravadas em {KNOWN.name}.")


if __name__ == "__main__":
    main()
