"""Hook opcional de PreToolUse, desligado por padrão: recusa ações que uma revisão nunca precisa.

É uma rede contra engano, não uma cela. Ele lê o texto do comando: um script, uma variável ou outro programa que faça a
mesma coisa passa. O que impede de verdade é não ter a ferramenta, como nos subagentes, e as permissões do GitHub.
"""

import json
import re
import sys

_GIT = r"\bgit\b(?:\s+-\S+(?:\s+[^\s-]\S*)?)*\s+"
_FORBIDDEN = (
    (_GIT + r"push\b[^|;&\n]*(?:\s--force|\s-[a-z]*f\b|\s\+\S)", "push forçado"),
    (_GIT + r"push\b[^|;&\n]*(?:\s|:)(?:refs/heads/)?main\b", "push direto na main"),
    (_GIT + r"push\b[^|;&\n]*(?:\s--delete|\s-d\b|\s--mirror|\s--tags)", "apagar ou espelhar referências"),
    (
        _GIT + r"(?:reset\s+[^|;&\n]*--hard|clean\b|rebase\b|stash\b|filter-branch\b|filter-repo\b)",
        "reescrita ou descarte",
    ),
    (
        _GIT + r"(?:worktree\s+(?:prune|remove)|branch\s+[^|;&\n]*-D\b|update-ref\b)",
        "worktree ou branch de outra sessão",
    ),
    (_GIT + r"config\s+[^|;&\n]*--(?:global|system)", "configuração global do Git"),
    (r"\bgh\s+pr\s+(?:merge|ready|close|review|comment|edit)\b", "mudar ou comentar um PR"),
    (r"\bgh\s+issue\s+(?:close|delete|comment|edit|transfer)\b", "mudar ou comentar uma Issue"),
    (r"\bgh\s+(?:workflow\s+run|release\s+create|secret|variable\s+set|repo\s+(?:edit|delete))\b", "mudar o GitHub"),
    (r"\bgh\s+api\b[^|;&\n]*(?:-X|--method)[\s=]*(?:post|put|patch|delete)\b", "escrita pela API do GitHub"),
    (r"\bgh\s+api\b[^|;&\n]*\s(?:-f|-F|--field|--raw-field|--input)\b", "escrita pela API do GitHub"),
    (r"\bdocker\b[^|;&\n]*\s(?:down|rm|stop|kill|prune)\b", "contêiner compartilhado"),
    (r"\balembic\s+(?:upgrade|downgrade|stamp)\b", "migração em um banco"),
)
_WRITERS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}


def refusal(call: dict) -> str | None:
    """O motivo da recusa, ou None. Um pedido que não dá para ler é recusado."""
    name, given = call.get("tool_name"), call.get("tool_input")
    if not isinstance(name, str) or not isinstance(given, dict):
        return "pedido em formato desconhecido"
    if name in _WRITERS:
        return "uma revisão não altera arquivos"
    if name in ("Bash", "PowerShell", "Monitor"):
        command = given.get("command")
        if not isinstance(command, str):
            return "comando ausente"
        # Uma quebra com barra ou crase continua a mesma linha.
        command = re.sub(r"[\\`]\r?\n", " ", command)
        for pattern, reason in _FORBIDDEN:
            if re.search(pattern, command, re.IGNORECASE if "gh" in pattern[:6] else 0):
                return reason
    return None


def main(stream=None) -> int:
    try:
        call = json.loads((stream or sys.stdin.buffer).read())
        reason = refusal(call if isinstance(call, dict) else {})
    except Exception as error:  # qualquer defeito aqui recusa: só a saída 2 bloqueia, e a 1 deixaria passar
        reason = f"o hook não conseguiu ler o pedido ({type(error).__name__})"
    if reason is None:
        return 0
    sys.stderr.write(f"Recusado durante a revisão do Teseu: {reason}. Peça à pessoa que faça, se for o caso.\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
