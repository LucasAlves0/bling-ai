"""A cadeia de migrações, lida como texto. Nenhum arquivo é importado ou executado."""

import ast
import re

# O que o Alembic lê no topo de cada arquivo. A política do projeto é uma linha só (docs/DATABASE.md).
_NAMES = ("revision", "down_revision", "branch_labels", "depends_on")
# O topo de uma migração do projeto só tem isto. Aceitar o conhecido é mais seguro do que proibir truques um a um.
_SHAPES = (ast.Assign, ast.AnnAssign, ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef)
# Estas podem trocar um valor sem que ele apareça como atribuição.
_HIDDEN = ("globals", "locals", "vars", "exec", "eval", "setattr", "delattr")


def problems(files: dict[str, str], folder: str) -> tuple[list[str], str | None]:
    """Os problemas da cadeia inteira, e a ponta se ela for uma linha só. Uma forma não reconhecida é um problema."""
    found: list[str] = []
    known: dict[str, tuple[str | None, str]] = {}
    for name in sorted(files):
        inner = name.removeprefix(folder).strip("/")
        if not inner.endswith(".py") or inner.split("/")[-1].startswith("__init__"):
            continue
        if "/" in inner:
            found.append(f"{name}: migração em subpasta, que o Alembic não lê")
            continue
        try:
            revision, parent = read(files[name])
        except ValueError as error:
            found.append(f"{name}: {error}")
            continue
        if revision in known:
            found.append(f"{name}: a revisão {revision} se repete, e já está em {known[revision][1]}")
        else:
            known[revision] = (parent, name)
    if not known:
        return [*found, "nenhuma migração reconhecida"], None
    shape = _shape({revision: parent for revision, (parent, _) in known.items()})
    tips = set(known) - {parent for parent, _ in known.values()}
    return found + shape, next(iter(tips)) if len(tips) == 1 and not found + shape else None


def _shape(parents: dict[str, str | None]) -> list[str]:
    found = []
    children: dict[str, list[str]] = {}
    for revision, parent in sorted(parents.items()):
        if parent == revision:
            found.append(f"a revisão {revision} aponta para ela mesma")
        elif parent is not None and parent not in parents:
            found.append(f"a revisão anterior {parent} não existe")
        if parent is not None:
            children.setdefault(parent, []).append(revision)
    found += [f"duas migrações partem da {parent}: {', '.join(c)}" for parent, c in children.items() if len(c) > 1]
    roots = [revision for revision, parent in sorted(parents.items()) if parent is None]
    if len(roots) != 1:
        found.append(f"a cadeia tem {len(roots)} começos{': ' + ', '.join(roots) if roots else ''}")
    tips = sorted(set(parents) - set(children))
    if len(tips) != 1:
        found.append(f"a cadeia tem {len(tips)} pontas{': ' + ', '.join(tips) if tips else ''}")
    # Contar pontas não basta: um ciclo separado não tem nenhuma, e a cadeia parece inteira.
    reached, waiting = set(), list(roots)
    while waiting:
        revision = waiting.pop()
        if revision not in reached:
            reached.add(revision)
            waiting += children.get(revision, [])
    lost = sorted(set(parents) - reached)
    if lost and roots:
        found.append(f"fora da cadeia que começa em {', '.join(roots)}: {', '.join(lost)}")
    for cycle in _cycles(parents):
        if len(cycle) > 1:
            found.append(f"ciclo entre {', '.join(cycle)}")
    return found


def _cycles(parents: dict[str, str | None]) -> list[list[str]]:
    """Cada migração tem um anterior só: basta segui-lo até repetir ou acabar."""
    done: set[str] = set()
    cycles = []
    for start in sorted(parents):
        path: list[str] = []
        at: str | None = start
        while at in parents and at not in done and at not in path:
            path.append(at)
            at = parents[at]
        if at in path:
            cycles.append(sorted(path[path.index(at) :]))
        done.update(path)
    return cycles


def read(text: str) -> tuple[str, str | None]:
    """A revisão e a anterior. Só atribuições simples no topo do arquivo; o resto não dá para saber sem executar."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as error:
        raise ValueError(f"não é Python que se possa ler: {type(error).__name__}") from error
    values: dict[str, ast.expr] = {}
    simple = set()
    for node in tree.body:
        text_only = isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        if not isinstance(node, _SHAPES) and not text_only:
            raise ValueError(f"comando no topo do arquivo, na linha {node.lineno}: não se lê sem executar")
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target = node.target
        else:
            continue
        if isinstance(target, ast.Name) and target.id in _NAMES:
            if target.id in values:
                raise ValueError(f"`{target.id}` é definida mais de uma vez")
            values[target.id] = node.value
            simple.add(target)
    for name in _bound(tree, simple):
        if name in (*_NAMES, *_HIDDEN, "*"):
            shown = "o arquivo muda o próprio módulo" if name == "*" else f"`{name}` é definida ou usada"
            raise ValueError(f"{shown} de um jeito que não se lê sem executar")
    for name in ("revision", "down_revision"):
        if name not in values:
            raise ValueError(f"`{name}` não encontrada")
    for name in ("branch_labels", "depends_on"):
        if name in values and _literal(values[name], name) is not None:
            raise ValueError(f"`{name}` não é usada na cadeia linear do projeto")
    revision, parent = _literal(values["revision"], "revision"), _literal(values["down_revision"], "down_revision")
    if revision is None:
        raise ValueError("`revision` vazia")
    return revision, parent


def _literal(value: ast.expr, name: str) -> str | None:
    if isinstance(value, ast.Tuple | ast.List):
        raise ValueError(f"`{name}` tem mais de um valor: a política é uma cadeia linear, sem junções")
    if not isinstance(value, ast.Constant) or not (value.value is None or isinstance(value.value, str)):
        raise ValueError(f"`{name}` não é um texto simples")
    if value.value is not None and not re.fullmatch(r"\w+", value.value):
        raise ValueError(f"`{name}` fora do formato: {value.value[:40]!r}")
    return value.value


def _bound(tree: ast.Module, simple: set[ast.Name]) -> list[str]:
    """O que mais o topo do arquivo define ou pode mudar: em um `if`, por importação, por função ou desempacotado."""
    found: list[str] = []
    waiting: list[ast.AST] = list(tree.body)
    while waiting:
        node = waiting.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            found.append(node.name)
            for inner in ast.walk(node):
                # Dentro de uma função o nome é outro, a não ser que ela o declare global ou mexa no módulo.
                if isinstance(inner, ast.Global):
                    found += inner.names
                elif isinstance(inner, ast.Name) and inner.id in _HIDDEN:
                    found.append(inner.id)
            continue
        if isinstance(node, ast.Name) and node not in simple:
            # `__file__` é só leitura; os outros nomes assim dão acesso ao próprio módulo.
            if not isinstance(node.ctx, ast.Load) or node.id in _HIDDEN:
                found.append(node.id)
            elif node.id.startswith("__") and node.id != "__file__":
                found.append("*")
        elif isinstance(node, ast.Attribute | ast.Subscript):
            if not isinstance(node.ctx, ast.Load) or str(getattr(node, "attr", "")).startswith("__"):
                found.append("*")
        elif isinstance(node, ast.alias):
            found.append(node.asname or node.name.split(".")[0])
        waiting += ast.iter_child_nodes(node)
    return found
