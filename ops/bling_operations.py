"""O contrato público do Bling, reduzido ao que o Teseu precisa, e a matriz de cobertura.

    python -m ops.bling_operations read openapi.json   regrava app/erp/operations.json a partir do arquivo publicado
    python -m ops.bling_operations matrix              regrava docs/BLING_COVERAGE.md

Não usa a rede e não acessa nenhuma conta: quem baixa o arquivo público é uma pessoa.
"""

import argparse
import hashlib
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from app.erp.coverage import DOCUMENT, OPERATIONS_FILE, matrix


def _follow(whole: dict[str, Any], part: dict[str, Any], seen: tuple[str, ...]) -> tuple[dict[str, Any], tuple]:
    while "$ref" in part:
        name = part["$ref"]
        if name in seen:
            return {}, seen
        seen, found = (*seen, name), whole
        for step in name.removeprefix("#/").split("/"):
            found = found[step.replace("~1", "/").replace("~0", "~")]
        part = found
    return part, seen


def _leaves(whole: dict[str, Any], schema: dict[str, Any], before: str = "", seen: tuple[str, ...] = ()) -> Iterator:
    schema, seen = _follow(whole, schema, seen)
    together = [one for name in ("allOf", "oneOf", "anyOf") for one in schema.get(name, [])]
    for one in together:
        yield from _leaves(whole, one, before, seen)
    if "items" in schema:
        yield from _leaves(whole, schema["items"], f"{before}[]", seen)
    elif "properties" in schema:
        for name, inner in schema["properties"].items():
            yield from _leaves(whole, inner, f"{before}.{name}" if before else name, seen)
    elif not together and before:
        yield before


def _parameter(found: dict[str, Any]) -> tuple[str, str]:
    """“/integer!”: no caminho e obrigatório. “integer[]”: uma lista."""
    schema = found.get("schema", {})
    kind = schema.get("items", {}).get("type", "string") + "[]" if schema.get("type") == "array" else schema.get("type")
    placed, needed = "/" if found["in"] == "path" else "", "!" if found.get("required") else ""
    return found["name"].removesuffix("[]"), f"{placed}{kind or 'string'}{needed}"


def read(document: bytes) -> dict[str, Any]:
    whole = json.loads(document)
    operations = []
    for path, methods in sorted(whole["paths"].items()):
        if "get" not in methods:
            continue
        given = [
            _follow(whole, one, ())[0]
            for one in (*methods.get("parameters", []), *methods["get"].get("parameters", []))
        ]
        answer = _follow(whole, methods["get"]["responses"].get("200", {}), ())[0]
        schema = next(iter(answer.get("content", {}).values()), {}).get("schema", {})
        parameters = dict(sorted(map(_parameter, given), key=lambda one: one[1].startswith("/")))
        # O que está no caminho é obrigatório, mesmo que o arquivo repita o nome como filtro.
        named = {name: f"/{parameters.get(name, 'integer').strip('/!')}!" for name in re.findall(r"{(\w+)}", path)}
        operations.append(
            {
                "path": path,
                "module": methods["get"]["tags"][0],
                "parameters": {**{k: v for k, v in parameters.items() if not v.startswith("/")}, **named},
                "fields": sorted(set(_leaves(whole, schema))),
            }
        )
    return {"sha256": hashlib.sha256(document).hexdigest(), "operations": operations}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=["read", "matrix"])
    parser.add_argument("file", type=Path, nargs="?")
    asked = parser.parse_args()
    if asked.what == "matrix":
        DOCUMENT.write_text(matrix(), encoding="utf-8", newline="\n")
    elif asked.file is None:
        parser.error("read precisa do arquivo.")
    else:
        lines = read(asked.file.read_bytes())
        body = ",\n".join(json.dumps(one, ensure_ascii=False) for one in lines["operations"])
        OPERATIONS_FILE.write_text(
            f'{{"sha256": "{lines["sha256"]}", "operations": [\n{body}\n]}}\n', encoding="utf-8", newline="\n"
        )


if __name__ == "__main__":
    main()
