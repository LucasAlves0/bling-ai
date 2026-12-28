"""`python -m tools.teseu <comando>`. Saída em JSON; 0 é aprovado, 1 é reprovado e 2 é não deu para saber."""

import argparse
import json
import sys
from pathlib import Path

from tools.teseu import checks, config, gate, report, scope
from tools.teseu.shell import Unavailable, commit, outside


def main(arguments: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # o console do Windows usaria cp1252
    options = _parser().parse_args(arguments)
    try:
        return options.run(options)
    except (Unavailable, scope.Unclear) as error:
        _show({"error": str(error), "verdict": "insufficient_evidence"})
        return 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m tools.teseu", description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    commands = parser.add_subparsers(required=True, metavar="comando")

    def add(name, run, text):
        command = commands.add_parser(name, help=text)
        command.set_defaults(run=run)
        return command

    item = add("scope", _scope, "prova os SHAs e escolhe os especialistas")
    item.add_argument("mode", nargs="?", default="standard")
    _range(item)
    item.add_argument("--issue", type=int, action="append", default=[])
    item.add_argument("--export", type=Path, help="pasta temporária nova, para o diff e uma cópia do head")
    item = add("ci", _ci, "o CI de um SHA exato")
    item.add_argument("sha")
    item = add("migrations", _migrations, "cadeia de migrações e edição das publicadas")
    _range(item, pulls=False)
    item = add("gate", _gate, "a parte determinística do release gate")
    _range(item)
    item.add_argument("--debt", action="append", default=[])
    item.add_argument("--report", type=Path)
    item = add("config", _config, "valida skills, subagentes e referências")
    item = add("state", _state, "guarda ou compara o estado do repositório")
    item.add_argument("action", choices=("save", "compare"))
    item.add_argument("file", type=Path)
    item = add("report", _report, "confere o relatório e escreve o Markdown")
    item.add_argument("file", type=Path, help="JSON do relatório, ou - para a entrada padrão")
    item.add_argument("--out", type=Path)
    item = add("merge", _merge, "reúne achados de vários revisores e aponta possíveis repetidos")
    item.add_argument("files", type=Path, nargs="+", help="JSON de cada revisor, ou - com `sources` e `decisions`")
    item.add_argument(
        "--confirm", type=Path, help="JSON com as consolidações decididas: keep, merge, reason, confirmed_by"
    )
    return parser


def _range(command, pulls=True) -> None:
    command.add_argument("--base")
    command.add_argument("--head")
    if pulls:
        command.add_argument("--pr", type=int, action="append", default=[], help="repita, da base para o topo")


def _scope(options) -> int:
    found = scope.resolve(
        options.repo, mode=options.mode, base=options.base, head=options.head, pulls=options.pr, issues=options.issue
    )
    if options.export:
        found["export"] = scope.export(options.repo, found, outside(options.repo, options.export))
    _show(found)
    return 0


def _ci(options) -> int:
    found = checks.ci(options.repo, commit(options.repo, options.sha))
    _show(found)
    return {"success": 0, "failure": 1}.get(found["state"], 2)


def _migrations(options) -> int:
    base = commit(options.repo, options.base or "origin/main")
    found = checks.migrations(options.repo, base, commit(options.repo, options.head or "HEAD"))
    _show(found)
    return 0 if found["ok"] else 1


def _gate(options) -> int:
    review = _load(options.report) if options.report else None
    found = gate.evaluate(
        options.repo, pulls=options.pr, base=options.base, head=options.head, debts=options.debt, review=review
    )
    _show(found)
    return {"blocked": 1, "insufficient_evidence": 2}.get(found["ceiling"], 0)


def _config(options) -> int:
    problems = config.validate(options.repo)
    _show({"ok": not problems, "problems": problems, "notes": config.notes(options.repo)})
    return 1 if problems else 0


def _state(options) -> int:
    now = checks.state(options.repo)
    if options.action == "save":
        target = outside(options.repo, options.file)
        target.write_text(json.dumps(now), encoding="utf-8")
        _show({"saved": str(target), "head": now["head"]})
        return 0
    changes = checks.compare(_load(options.file), now)
    _show({"ok": not changes, "changes": changes})
    return 1 if changes else 0


def _report(options) -> int:
    found = _load(options.file)
    examined = report.examine(found, options.repo)
    evidence = {"evidence": "insufficient" if examined.lacking else "sufficient", "lacking": examined.lacking}
    if not examined.ok:
        # Com a forma errada, a pergunta sobre a evidência não tem resposta.
        _show({"ok": False, "problems": examined.problems + examined.verdict} | ({} if examined.problems else evidence))
        return 1
    text = report.render(found)
    if options.out:
        outside(options.repo, options.out).write_text(text, encoding="utf-8", newline="\n")
        _show({"ok": True, "written": str(options.out), **evidence})
    else:
        sys.stdout.write(text)
    return 0


def _merge(options) -> int:
    sources, decisions = {}, []
    given = [(path.name, _load(path)) for path in options.files]
    if [str(path) for path in options.files] == ["-"]:
        # Quem revisa não grava arquivos: tudo vem pela entrada padrão, em um objeto só.
        whole = given[0][1]
        if not isinstance(whole, dict) or not isinstance(whole.get("sources"), dict):
            raise Unavailable('pela entrada padrão, use {"sources": {"security": [...]}, "decisions": [...]}')
        given, decisions = list(whole["sources"].items()), whole.get("decisions", [])
    for name, found in given:
        findings = found.get("findings") if isinstance(found, dict) else found
        if not isinstance(findings, list) or not all(isinstance(one, dict) for one in findings):
            raise Unavailable(f"{name} não traz uma lista de achados")
        if name in sources:
            raise Unavailable(f"dois arquivos chamados {name}: a origem dos achados se confundiria")
        sources[name] = findings
    decisions = _load(options.confirm) if options.confirm else decisions
    try:
        if not isinstance(decisions, list) or not all(isinstance(one, dict) for one in decisions):
            raise ValueError("as decisões precisam ser uma lista de objetos")
        _show(report.merge(sources, decisions))
    except ValueError as error:
        _show({"ok": False, "problems": [str(error)]})
        return 1
    return 0


def _load(path: Path):
    try:
        text = sys.stdin.buffer.read().decode("utf-8") if str(path) == "-" else path.read_text(encoding="utf-8-sig")
        return json.loads(text)
    except (OSError, ValueError) as error:
        raise Unavailable(f"não foi possível ler {path}: {type(error).__name__}") from error


def _show(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    sys.exit(main())
