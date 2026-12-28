"""Classificação de risco por caminho e por sinal no diff, o modo recomendado e a escolha dos especialistas.

É uma triagem, não uma prova: ela decide quem olha primeiro. O orquestrador pode acrescentar um especialista, com
justificativa. Um obrigatório que não atuou impede o parecer favorável (tools/teseu/report.py).
"""

import re
from dataclasses import dataclass, field
from fnmatch import fnmatch

SPECIALISTS = ("security", "ai", "quality")
AGENTS = {"security": "teseu-security-reviewer", "ai": "teseu-ai-reviewer", "quality": "teseu-quality-reviewer"}
MODES = ("quick", "standard", "deep")

# (padrão, assunto, pesos). 3 é risco alto; 1 é só um sinal.
_PATHS = (
    ("app/access/*", "acesso e sessões", {"security": 3}),
    ("app/route_rules.py", "rotas e autorização", {"security": 3}),
    ("app/http_security.py", "rotas e autorização", {"security": 3}),
    ("app/web.py", "rotas e autorização", {"security": 3}),
    ("app/routers/*", "rotas e autorização", {"security": 2, "quality": 1}),
    ("app/routers/chat.py", "assistente", {"ai": 3, "security": 2}),
    ("app/routers/conversations.py", "assistente", {"ai": 2, "security": 3}),
    ("app/routers/memory.py", "assistente", {"ai": 2, "security": 2}),
    ("app/assistant/*", "assistente", {"ai": 3, "security": 1, "quality": 1}),
    ("app/assistant/streaming.py", "transmissão da resposta", {"security": 3}),
    ("app/assistant/fence.py", "travas e revogação", {"security": 3}),
    ("app/assistant/conversations.py", "conversas privadas", {"security": 3, "quality": 2}),
    ("app/assistant/temporary.py", "conversas privadas", {"security": 3, "quality": 2}),
    ("app/assistant/retention.py", "conversas privadas", {"security": 2, "quality": 2}),
    ("app/assistant/ledger.py", "orçamento", {"ai": 3, "quality": 3}),
    ("app/assistant/providers/*", "provedores de modelo", {"ai": 3, "security": 1}),
    ("app/chat_model.py", "provedores de modelo", {"ai": 3}),
    ("app/attachments/*", "anexos", {"security": 3, "ai": 1, "quality": 1}),
    ("app/bling_mcp.py", "conexão com o Bling", {"security": 3, "ai": 1}),
    ("app/mcp_auth.py", "conexão com o Bling", {"security": 3}),
    ("app/integrations/*", "conexão com o Bling", {"security": 3}),
    ("app/keyring.py", "credenciais", {"security": 3}),
    ("app/log_safety.py", "credenciais", {"security": 3}),
    ("app/config.py", "configuração", {"security": 1, "quality": 1}),
    ("app/database/migrations/*", "migrações", {"security": 3, "quality": 3}),
    ("app/database/*", "banco", {"security": 2, "quality": 2}),
    ("app/jobs/*", "fila e worker", {"quality": 3}),
    ("app/pos/*", "vendas do caixa", {"quality": 3, "security": 2}),
    ("app/offers/*", "sugestões de venda", {"quality": 3, "security": 2}),
    ("app/insights/*", "painel e indicadores", {"quality": 3, "security": 2}),
    ("app/business_rules/*", "regras de negócio", {"quality": 3}),
    ("app/sales_*.py", "consultas de vendas", {"quality": 3, "security": 1}),
    ("app/products/*", "consultas de produtos", {"quality": 3, "security": 1}),
    ("app/static/*", "interface", {"quality": 2}),
    ("app/*", "aplicação", {"quality": 1}),
    ("ops/backup.py", "backup", {"security": 3, "quality": 2}),
    ("ops/provision.py", "banco", {"security": 3, "quality": 1}),
    ("ops/evaluation/*", "avaliação do assistente", {"ai": 2, "quality": 1}),
    ("ops/*", "operação", {"security": 1, "quality": 2}),
    ("tests/*", "testes", {"quality": 1}),
    (".github/workflows/*", "CI", {"quality": 2, "security": 1}),
    ("compose.yaml", "ambiente", {"quality": 1, "security": 1}),
    ("requirements*.txt", "dependências", {"security": 2, "quality": 1}),
    ("package*.json", "dependências", {"security": 1, "quality": 1}),
    (".claude/*", "toolkit", {"quality": 1}),
    ("tools/teseu/*", "toolkit", {"quality": 2}),
)

# Só em linhas acrescentadas ou retiradas de código. Retirar uma trava é tão arriscado quanto acrescentar.
_SIGNALS = (
    (r"for update|with_for_update|advisory|\block table\b|skip locked", "travas", {"security": 2, "quality": 2}),
    (r"row level security|create policy|bypassrls|security definer|\bgrant\b|\brevoke\b", "RLS", {"security": 3}),
    (r"eventsource|event-stream|streamingresponse", "transmissão", {"security": 2}),
    (r"\bcompany_id\b|\bunit_id\b|set_config", "empresa e unidade", {"security": 2}),
    (r"\bprompt\b|\bgrounding\b|tool_call|system_message", "modelo", {"ai": 2}),
    (r"\bbudget\b|\breserve|\bsettle|micro_?usd|max_tokens", "orçamento", {"ai": 2, "quality": 1}),
    (r"asyncio\.(gather|create_task|taskgroup)|\bheartbeat\b|\blease\b", "concorrência", {"quality": 2}),
    (r"subprocess|\beval\(|\bexec\(|pickle|innerhtml", "execução ou injeção", {"security": 2}),
)

# Documentos por assunto. O leitor recebe só estes, e não os 40 arquivos de docs/.
_DOCS = (
    ("app/assistant/*", ("docs/ASSISTANT.md",)),
    ("app/routers/conversations.py", ("docs/ASSISTANT.md",)),
    ("app/routers/chat.py", ("docs/ASSISTANT.md",)),
    ("app/attachments/*", ("docs/ATTACHMENTS.md",)),
    ("app/access/sessions.py", ("docs/SESSIONS.md",)),
    ("app/routers/sessions.py", ("docs/SESSIONS.md",)),
    ("app/access/*", ("docs/ACCESS.md",)),
    ("app/route_rules.py", ("docs/ACCESS.md",)),
    ("app/integrations/*", ("docs/INTEGRATIONS.md", "docs/BLING.md")),
    ("app/bling_mcp.py", ("docs/INTEGRATIONS.md",)),
    ("app/mcp_auth.py", ("docs/BLING.md",)),
    ("app/jobs/*", ("docs/WORKER.md",)),
    ("app/pos/*", ("docs/POS_EVENTS.md", "docs/OPERATIONS.md")),
    ("app/offers/*", ("docs/OFFERS.md",)),
    ("app/insights/*", ("docs/PANEL.md",)),
    ("app/business_rules/*", ("docs/RULES.md",)),
    ("app/sales_*.py", ("docs/SALES.md",)),
    ("app/products/*", ("docs/PRODUCTS.md",)),
    ("app/database/*", ("docs/DATABASE.md",)),
    ("ops/backup.py", ("docs/BACKUP.md",)),
    ("app/static/*", ("docs/INTERFACE.md",)),
)
MAX_DOCS = 5
# Acima disto, uma mudança de risco baixo já não é pequena, e `quick` deixa de bastar.
SMALL_DIFF = 400
# O menor peso que cada modo não pode deixar sem ler. `quick` serve a um diff pequeno: lê tudo.
MUST_READ = {"quick": 0, "standard": 2, "deep": 1}
# A partir daqui, nenhum motivo dispensa a leitura.
NEVER_EXCLUDED = 2
# Acima disto, o diff é dividido por assunto em vez de lido de uma vez.
LARGE_DIFF = 2500


@dataclass
class Triage:
    scores: dict[str, int]
    topics: list[str]
    signals: list[str]
    level: str
    specialists: list[str]
    why: dict[str, list[str]] = field(default_factory=dict)


def classify(files: list[str], diff: str = "") -> Triage:
    scores = dict.fromkeys(SPECIALISTS, 0)
    why: dict[str, set[str]] = {name: set() for name in SPECIALISTS}
    topics: dict[str, None] = {}
    signals: dict[str, None] = {}
    for path in files:
        for pattern, topic, weights in _PATHS:
            if fnmatch(path, pattern):
                topics[topic] = None
                _add(scores, why, weights, f"{topic} ({pattern})")
    changed = _code_lines(diff)
    for pattern, topic, weights in _SIGNALS:
        if re.search(pattern, changed, re.IGNORECASE):
            signals[topic] = None
            _add(scores, why, weights, f"sinal no diff: {topic}")
    top = max(scores.values())
    return Triage(
        scores=scores,
        topics=list(topics),
        signals=list(signals),
        level={0: "nenhum", 1: "baixo", 2: "médio"}.get(top, "alto"),
        specialists=sorted((n for n in SPECIALISTS if scores[n]), key=lambda n: (-scores[n], SPECIALISTS.index(n))),
        why={name: sorted(reasons) for name, reasons in why.items() if reasons},
    )


def required(triage: Triage, mode: str) -> list[str]:
    """Quem precisa ter atuado para o parecer poder ser favorável. Não depende do que o relatório declara."""
    if mode not in MODES:
        raise ValueError(f"modo desconhecido: {mode}")
    if mode == "deep":
        # A qualidade entra sempre: é quem confere testes e regressões da entrega inteira.
        return [name for name in SPECIALISTS if triage.scores[name] >= 2 or name == "quality"]
    high = [name for name in triage.specialists if triage.scores[name] >= 3]
    # `quick` não chama ninguém. Se o risco é alto, a falta do especialista fica registrada, e não some.
    return high if mode == "quick" else high or triage.specialists[:1]


def choose(triage: Triage, mode: str) -> list[str]:
    """Quem é chamado. `quick` não chama ninguém: a própria sessão revisa o diff."""
    chosen = required(triage, mode)
    return [] if mode == "quick" else chosen


def optional(triage: Triage, mode: str) -> list[str]:
    """Quem tem um sinal menor. Só é chamado se a leitura do diff mostrar que vale a pena."""
    return [] if mode == "quick" else [n for n in triage.specialists if n not in required(triage, mode)]


def recommend(triage: Triage, lines: int) -> str:
    """O modo mais barato que ainda serve para este risco (Issue 173)."""
    if triage.scores["security"] >= 3 or triage.scores["ai"] >= 3:
        return "deep"
    if max(triage.scores.values()) >= 2 or lines > SMALL_DIFF and triage.level != "nenhum":
        return "standard"
    return "quick"


def parts(files: list[str], diff: str, chosen: list[str]) -> dict[str, list[str]]:
    """Os arquivos do assunto de cada especialista. O que não é de nenhum fica com a sessão, e nunca some."""
    texts = by_file(diff)
    found: dict[str, list[str]] = {name: [] for name in (*chosen, "session")}
    for path in files:
        scores = classify([path], texts.get(path, "")).scores
        owners = [name for name in chosen if scores[name]]
        for name in owners or ["session"]:
            found[name].append(path)
    return found


def weights(files: list[str], diff: str) -> dict[str, int]:
    """O maior peso de cada arquivo. Um documento sem assunto vale 0; o que a triagem não conhece vale 1, e não 0."""
    texts = by_file(diff)
    found = {}
    for path in files:
        document = path.endswith(".md") or path.startswith("docs/")
        found[path] = max(0 if document else 1, *classify([path], texts.get(path, "")).scores.values())
    return found


def by_file(diff: str) -> dict[str, str]:
    """O diff de cada arquivo. O nome vem de `+++`, ou de `---` se o arquivo foi apagado."""
    found: dict[str, str] = {}
    for piece in re.split(r"(?m)^(?=diff --git )", diff):
        header = piece.split("\n@@", 1)[0]
        names = [line[6:].rstrip("\t") for line in header.splitlines() if line.startswith(("+++ b/", "--- a/"))]
        if names:
            found[names[-1]] = piece
    return found


def documents(files: list[str]) -> list[str]:
    found: dict[str, None] = {}
    for pattern, names in _DOCS:
        if any(fnmatch(path, pattern) for path in files):
            found.update(dict.fromkeys(names))
    return list(found)[:MAX_DOCS]


def groups(files: list[str]) -> dict[str, list[str]]:
    """Os arquivos por pasta de assunto, para dividir um diff grande em leituras independentes."""
    parts: dict[str, list[str]] = {}
    for path in files:
        pieces = path.split("/")
        parts.setdefault("/".join(pieces[:2]) if len(pieces) > 2 else pieces[0], []).append(path)
    return parts


def _add(scores, why, weights, reason) -> None:
    for name, weight in weights.items():
        # O maior peso, e não a soma: cem arquivos de interface não valem uma política de RLS.
        scores[name] = max(scores[name], weight)
        why[name].add(reason)


def _code_lines(diff: str) -> str:
    """Linhas alteradas em arquivos de código. Um documento que cita `FOR UPDATE` não é um risco."""
    kept, code = [], False
    for line in diff.splitlines():
        if line.startswith("+++ ") or line.startswith("--- "):
            if line != "+++ /dev/null" and line != "--- /dev/null":
                name = line[6:]
                code = name.endswith((".py", ".js", ".mjs", ".sql", ".yml", ".yaml")) and not name.startswith("tests/")
        elif code and line[:1] in "+-":
            kept.append(line[1:])
    return "\n".join(kept)
