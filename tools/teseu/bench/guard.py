"""Barreira de uma execução da avaliação: recusa, antes de acontecer, o que não fica provado dentro da pasta.

`python tools/teseu/bench/guard.py <pasta>`, como hook PreToolUse da sessão que roda a execução. `build.settings` monta
a configuração, e nada a liga sozinha. O Claude Code só bloqueia com a saída 2, e um erro inesperado também sai com 2.

Não é um contêiner. Vale para as ferramentas do Claude Code, na sessão em que o hook foi ligado.
"""

import json
import sys
from pathlib import Path


def refusal(root: Path, event: dict) -> str | None:
    from tools.teseu.bench import contain, freeze

    tool, given = event["tool_name"], event["tool_input"]
    if not isinstance(tool, str) or not isinstance(given, dict):
        raise ValueError("pedido fora do formato")
    if tool in contain.COMMANDS:
        return "um comando pode abrir qualquer arquivo; use Read, Grep e Glob"
    state, shown = contain.judge(root, tool, given, event.get("cwd"))
    if state != contain.INSIDE:
        return f"fora da pasta da execução, ou sem como saber: {shown[:200]}"
    if contain.links(root):
        return "a pasta da execução tem um atalho"
    if tool in contain.WRITERS:
        target = Path(str(given.get("file_path") or given.get("notebook_path")))
        target = target if target.is_absolute() else Path(str(event.get("cwd"))) / target
        if tool != "Write" or target.resolve() != (root / freeze.RESULT).resolve():
            return f"só `{freeze.RESULT}` pode ser gravado"
    return None


def main() -> int:
    try:
        sys.stderr.reconfigure(encoding="utf-8")
        sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
        reason = refusal(Path(sys.argv[1]).resolve(strict=True), json.loads(sys.stdin.buffer.read().decode("utf-8")))
    except Exception as error:  # noqa: BLE001 - uma barreira que falha precisa fechar, e não abrir
        reason = f"não foi possível conferir: {type(error).__name__}"
    if reason:
        print(reason, file=sys.stderr)
    return 2 if reason else 0


if __name__ == "__main__":
    sys.exit(main())
