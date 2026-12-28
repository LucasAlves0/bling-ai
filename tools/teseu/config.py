"""Validação das skills, dos subagentes e das referências entre eles, sem abrir uma sessão."""

import re
from pathlib import Path

from tools.teseu import checks, risk
from tools.teseu.shell import git

SKILLS = ("teseu-review", "teseu-security", "teseu-ai-review", "teseu-quality", "teseu-release-gate")
METHOD = {
    "teseu-security-reviewer": "teseu-security",
    "teseu-ai-reviewer": "teseu-ai-review",
    "teseu-quality-reviewer": "teseu-quality",
}
READ_ONLY = {"Read", "Grep", "Glob"}
# Um campo com nome errado é ignorado em silêncio pelo Claude Code. Aqui ele é um problema.
_SKILL_FIELDS = {
    "name", "description", "when_to_use", "argument-hint", "arguments", "disable-model-invocation", "user-invocable",
    "allowed-tools", "disallowed-tools", "model", "effort", "context", "agent", "background", "hooks", "paths",
    "shell", "metadata", "license", "compatibility",
}  # fmt: skip
_AGENT_FIELDS = {
    "name", "description", "tools", "disallowedTools", "model", "permissionMode", "maxTurns", "skills", "mcpServers",
    "hooks", "memory", "background", "omitClaudeMd", "effort", "isolation", "color", "initialPrompt", "experimental",
    "autoCompactWindow",
}  # fmt: skip
_LISTING = 1536  # acima disto a descrição é cortada na lista de skills
_BODY = 500  # linhas; o que passa disto vai para um arquivo de apoio, lido só quando preciso


def validate(root: Path) -> list[str]:
    problems: list[str] = []
    skills = {}
    for name in SKILLS:
        path = root / ".claude" / "skills" / name / "SKILL.md"
        if not path.is_file():
            problems.append(f"skill ausente: {name}")
            continue
        fields, body = frontmatter(path.read_text(encoding="utf-8"))
        skills[name] = fields
        problems += [f"{name}: {text}" for text in _skill(name, fields, body)]
        problems += [f"{name}: {text}" for text in _links(root, path, body)]
    agents = root / ".claude" / "agents"
    for name, method in METHOD.items():
        path = agents / f"{name}.md"
        if not path.is_file():
            problems.append(f"subagente ausente: {name}")
            continue
        fields, body = frontmatter(path.read_text(encoding="utf-8"))
        problems += [f"{name}: {text}" for text in _agent(name, method, fields, body, skills)]
    for name in risk.AGENTS.values():
        if name not in METHOD:
            problems.append(f"a triagem escolhe um subagente sem metodologia: {name}")
    workflow = root / ".github" / "workflows" / "tests.yml"
    if workflow.is_file():
        text = workflow.read_text(encoding="utf-8")
        problems += [f"trabalho do CI não encontrado: {j}" for j in checks.REQUIRED_JOBS if f"name: {j}\n" not in text]
    for name in ("settings.json", "settings.local.json"):
        # O toolkit não versiona configuração que se aplique sozinha a quem abrir o repositório.
        if name == "settings.json" and (root / ".claude" / name).is_file():
            problems.append(".claude/settings.json versionado: hooks e permissões valeriam sem aprovação")
    return problems


def notes(root: Path) -> list[str]:
    """O aplicativo desktop abre um worktree com a configuração da pasta principal (visto na 2.1.358).

    As skills e os subagentes do worktree ficam invisíveis ali, sem erro nenhum. O terminal lê os do worktree.
    """
    here = Path(git(root, "rev-parse", "--show-toplevel").strip()).resolve()
    main = Path(git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()).resolve().parent
    if here == main:
        return []
    different = [
        path.relative_to(here).as_posix()
        for path in [*here.glob(".claude/skills/teseu-*/SKILL.md"), *here.glob(".claude/agents/teseu-*.md")]
        if not (main / path.relative_to(here)).is_file()
        or (main / path.relative_to(here)).read_bytes() != path.read_bytes()
    ]
    if not different:
        return []
    return [
        f"worktree: no aplicativo desktop valem as skills e os subagentes da pasta principal, e {len(different)} "
        "arquivos deste worktree não existem lá ou diferem. Para usar os daqui, abra `claude` em um terminal aqui"
    ]


def frontmatter(text: str) -> tuple[dict, str]:
    """O subconjunto de YAML usado aqui: `chave: valor` e listas com hífen. O que não couber é recusado."""
    lines = text.splitlines()
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        return {}, text
    end = lines.index("---", 1)
    fields: dict = {}
    key = None
    for line in lines[1:end]:
        item = re.fullmatch(r"\s+-\s+(.+)", line)
        pair = re.fullmatch(r"([A-Za-z_-]+):\s*(.*)", line)
        if item and key and isinstance(fields[key], list):
            fields[key].append(item[1].strip())
        elif pair:
            key = pair[1]
            value = pair[2].strip()
            fields[key] = value.strip("\"'") if value else []
            if re.search(r":\s", value) and value[:1] not in "\"'":
                fields["(yaml)"] = f"{key} tem dois-pontos sem aspas"
        elif line.strip():
            fields["(yaml)"] = f"linha não reconhecida: {line.strip()[:40]}"
    return fields, "\n".join(lines[end + 1 :])


def _skill(name: str, fields: dict, body: str) -> list[str]:
    problems = [f"campo desconhecido: {key}" for key in fields if key not in _SKILL_FIELDS and key != "(yaml)"]
    if "(yaml)" in fields:
        problems.append(fields["(yaml)"])
    if fields.get("name") != name:
        problems.append("o nome difere da pasta")
    size = len(str(fields.get("description", ""))) + len(str(fields.get("when_to_use", "")))
    if not 40 <= size <= _LISTING:
        problems.append(f"descrição com {size} caracteres")
    if len(body.splitlines()) > _BODY:
        problems.append(f"corpo com mais de {_BODY} linhas")
    manual = str(fields.get("disable-model-invocation", "false")).lower() == "true"
    if name in METHOD.values() and manual:
        problems.append("com `disable-model-invocation`, a metodologia não chega ao subagente")
    if name not in METHOD.values() and not manual:
        problems.append("precisa de `disable-model-invocation: true`: só uma pessoa inicia")
    allowed = str(fields.get("allowed-tools", ""))
    if re.search(r"\b(Write|Edit|NotebookEdit)\b|Bash\(\*\)|Bash(?!\()", allowed):
        problems.append("`allowed-tools` libera escrita ou qualquer comando")
    return problems


def _agent(name: str, method: str, fields: dict, body: str, skills: dict) -> list[str]:
    problems = [f"campo desconhecido: {key}" for key in fields if key not in _AGENT_FIELDS and key != "(yaml)"]
    if "(yaml)" in fields:
        problems.append(fields["(yaml)"])
    if fields.get("name") != name:
        problems.append("o nome difere do arquivo")
    if not fields.get("description"):
        problems.append("sem descrição, o Claude Code ignora o arquivo")
    tools = fields.get("tools") or []
    tools = {tool.strip() for tool in tools.split(",")} if isinstance(tools, str) else set(tools)
    if tools != READ_ONLY:
        # Sem `tools`, ele herdaria todas, inclusive escrita e conectores.
        problems.append(f"as ferramentas precisam ser exatamente {', '.join(sorted(READ_ONLY))}")
    if fields.get("skills") != [method]:
        problems.append(f"não carrega a metodologia {method}")
    if method not in skills:
        problems.append(f"a metodologia {method} não existe")
    if "não confiáve" not in body:
        problems.append("não diz que o material revisado é não confiável")
    return problems


def _links(root: Path, path: Path, body: str) -> list[str]:
    problems = []
    for target in re.findall(r"\]\(([^)#]+)(?:#[^)]*)?\)", body):
        if "://" not in target and not (path.parent / target).resolve().exists():
            problems.append(f"link quebrado: {target}")
    for target in re.findall(r"`((?:docs|tools|app|ops)/[\w/.-]+\.\w+)`", body):
        if not (root / target).exists():
            problems.append(f"arquivo citado que não existe: {target}")
    return problems
