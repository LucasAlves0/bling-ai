"""`python -m tools.teseu.bench <comando>`: monta, confere e audita uma execução. Nenhum comando chama um modelo."""

import argparse
import json
import sys
from pathlib import Path

from tools.teseu.bench import build, evidence, freeze, measure
from tools.teseu.shell import Unavailable, outside


def main(arguments: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="python -m tools.teseu.bench", description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    commands = parser.add_subparsers(required=True, metavar="comando")
    item = commands.add_parser("prepare", help="monta a pasta e grava o registro fora dela")
    item.set_defaults(run=_prepare)
    item.add_argument("case")
    item.add_argument("arm", choices=build.ARMS)
    item.add_argument("folder", type=Path, help="pasta nova, dentro de uma pasta só dela")
    item.add_argument("--commit", required=True, help="SHA completo do toolkit congelado")
    item.add_argument("--record", type=Path, required=True, help="arquivo novo, longe da pasta da execução")
    item.add_argument("--model", required=True)
    item.add_argument("--claude-code", required=True)
    item = commands.add_parser("check", help="confere o material, as versões e a configuração")
    item.set_defaults(run=_check)
    item.add_argument("when", choices=("before", "after"))
    item.add_argument("record", type=Path)
    item.add_argument("--commit", required=True)
    item = commands.add_parser("audit", help="lê as transcrições depois do fato")
    item.set_defaults(run=_audit)
    item.add_argument("record", type=Path)
    item.add_argument("transcripts", type=Path, nargs="+")
    commands.add_parser("evidence", help="confere a evidência publicada").set_defaults(run=_evidence)
    options = parser.parse_args(arguments)
    try:
        return options.run(options)
    except (Unavailable, OSError, ValueError) as error:
        _show({"ok": False, "error": str(error)})
        return 2


def _prepare(options) -> int:
    target = outside(options.repo, options.record)
    if target.is_relative_to(options.folder.resolve().parent) or target.exists():
        raise Unavailable("o registro diz o caso e o braço: grave em um arquivo novo, longe da pasta da execução")
    found = [case for case in build.cases() if case["id"] == options.case]
    if not found:
        raise Unavailable(f"caso desconhecido: {options.case}")
    # Antes de montar: um toolkit alterado não produz nem a pasta.
    changed = freeze.running(options.repo, options.commit)
    if changed:
        raise Unavailable(f"o toolkit difere do commit congelado: {'; '.join(changed[:3])}")
    folder = build.build(options.repo, options.folder, found[0], options.arm, options.commit)
    saved = freeze.record(
        options.repo,
        options.commit,
        folder,
        model=options.model,
        claude_code=options.claude_code,
        case=options.case,
        arm=options.arm,
        settings=build.settings(folder),
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(saved, ensure_ascii=False, indent=1), encoding="utf-8")
    _show({"ok": True, "folder": str(folder), "record": str(target), "versions": saved["versions"]})
    return 0


def _check(options) -> int:
    saved = freeze.load(options.record)
    problems = freeze.check(options.repo, saved, options.commit, finished=options.when == "after")
    _show({"ok": not problems, "problems": problems})
    return 1 if problems else 0


def _audit(options) -> int:
    found = measure.audit(Path(freeze.load(options.record)["folder"]), options.transcripts)
    _show(found)
    return {"contained": 0, "violated": 1}.get(found["isolation"], 2)


def _evidence(options) -> int:
    problems = evidence.verify()
    _show({"ok": not problems, "problems": problems})
    return 1 if problems else 0


def _show(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    sys.exit(main())
