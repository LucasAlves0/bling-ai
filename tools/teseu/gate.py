"""A parte determinística do release gate. O resultado é um teto: a revisão só pode torná-lo mais cauteloso."""

from pathlib import Path

from tools.teseu import checks, report, scope
from tools.teseu.shell import Unavailable, git, grep, is_ancestor

# As quatro que o proprietário pediu sempre. As demais entram pelos arquivos da entrega ou por `--debt`.
ALWAYS = ("DT-27", "DT-52", "DT-54", "DT-55")
OK, FAIL, UNKNOWN, HUMAN = "ok", "fail", "unknown", "human"


def evaluate(repo: Path, *, pulls=(), base=None, head=None, debts=(), review=None) -> dict:
    found = scope.resolve(repo, mode="standard", base=base, head=head, pulls=pulls)
    sha = found["head_sha"]
    results = [_check("scope", OK, f"{found['merge_base'][:7]}..{sha[:7]}, {len(found['files'])} arquivos")]
    results += _pulls(repo, [scope.pull(repo, number) for number in pulls], sha)
    results.append(_ci(repo, sha))
    results.append(_migrations(repo, found))
    results.append(_tests(found["files"]))
    results.append(_documents(found["files"]))
    results.append(_tree(repo, sha))
    results.append(_report(repo, review, found))
    states = checks.debts(repo, sha, list(dict.fromkeys((*ALWAYS, *found["gates"], *debts))))
    for name, item in states.items():
        # Uma dívida aberta não impede a revisão; impede a ativação que ela guarda, e quem decide é uma pessoa.
        detail = item["detail"] if item["state"] != "open" else f"aberta; bloqueia: {item['when']}"
        results.append(_check(name, UNKNOWN if item["state"] == "unknown" else HUMAN, detail))
    results.append(_check("acceptance", HUMAN, "auditoria independente do GPT e aceite de Lucas não são verificáveis"))
    return {
        "head_sha": sha,
        "base_sha": found["base_sha"],
        "prs": found["prs"],
        "checks": results,
        "ceiling": ceiling(results),
        "authorizes": [],  # nenhum estado autoriza merge, deploy ou ativação
    }


def ceiling(results: list[dict]) -> str:
    states = {item["state"] for item in results}
    if FAIL in states:
        return "blocked"
    if UNKNOWN in states:
        return "insufficient_evidence"
    return "favorable_with_reservations" if HUMAN in states else "favorable"


def _check(name: str, state: str, detail: str) -> dict:
    return {"id": name, "state": state, "detail": detail}


def _pulls(repo: Path, pulls: list[dict], sha: str) -> list[dict]:
    if not pulls:
        return [_check("pull-request", UNKNOWN, "nenhum PR informado: base, Draft e fechamento não conferidos")]
    results = []
    for item in pulls:
        name, problems = f"pr-{item['number']}", []
        if item["state"] != "open":
            problems.append(f"estado {item['state']}")
        if not item["draft"]:
            problems.append("fora de Draft: confirme se houve aceite")
        if item["closes"]:
            problems.append(f"o texto fecha a Issue {item['closes'][0]} ao entrar; use `Refs`")
        try:
            # A ponta no servidor: a referência local pode estar atrasada, e buscar mudaria as referências.
            listed = git(repo, "ls-remote", "origin", f"refs/heads/{item['base']}").split()
            if not listed:
                problems.append(f"a base {item['base']} não existe mais no servidor")
            elif not is_ancestor(repo, listed[0], item["head_sha"]):
                problems.append(f"a base {item['base']} tem commits que faltam no PR")
        except Unavailable as error:
            results.append(_check(f"{name}-base", UNKNOWN, str(error)))
        results.append(_check(name, FAIL if problems else OK, "; ".join(problems) or f"Draft, {item['base']}"))
    if pulls[-1]["head_sha"] != sha:
        results.append(_check("head", FAIL, "o último PR aponta para outro commit"))
    return results


def _ci(repo: Path, sha: str) -> dict:
    found = checks.ci(repo, sha)
    state = {"success": OK, "failure": FAIL}.get(found["state"], UNKNOWN)
    jobs = "; ".join(f"{name}: {result}" for name, result in found["jobs"].items() if result != "success")
    return _check(
        "ci", state, f"{found['state']} em {sha[:7]}" + (f" ({jobs or found['detail']})" if state != OK else "")
    )


def _migrations(repo: Path, found: dict) -> dict:
    result = checks.migrations(repo, found["merge_base"], found["head_sha"])
    added = f"ponta {result['tip']}, {len(result['added'])} novas"
    return _check("migrations", OK if result["ok"] else FAIL, "; ".join(result["problems"]) or added)


def _tests(files: list[str]) -> dict:
    product = [name for name in files if name.startswith(("app/", "ops/"))]
    tests = [name for name in files if name.startswith("tests/")]
    if product and not tests:
        return _check("tests", FAIL, f"{len(product)} arquivos do produto mudaram, e nenhum teste")
    return _check("tests", OK, f"{len(tests)} arquivos de teste no diff; a relevância é da revisão")


def _documents(files: list[str]) -> dict:
    wanted = scope.risk.documents(files)
    missing = [name for name in wanted if name not in files]
    if missing:
        return _check("documentation", HUMAN, f"não mudaram: {', '.join(missing)}; confirme se precisavam")
    return _check("documentation", OK, "os documentos dos assuntos tocados mudaram, ou não há documento próprio")


def _tree(repo: Path, sha: str) -> dict:
    # A árvore inteira, em uma busca: uma marca que veio de um merge pode estar fora do diff.
    marked = sorted({name for name, _ in grep(repo, sha, "^(<<<<<<<|>>>>>>>) ")})
    secret = [n for n in git(repo, "ls-tree", "-r", "-z", "--name-only", sha).split("\0") if n.split("/")[-1] == ".env"]
    problems = [f"marca de conflito em {name}" for name in marked] + [f"{name} versionado" for name in secret]
    return _check("tree", FAIL if problems else OK, "; ".join(problems) or "sem marcas de conflito nem .env")


def _report(repo: Path, given, found: dict) -> dict:
    """O relatório passa pelo mesmo validador da revisão. `evidence` separa o que falta do que está errado."""

    def result(state: str, evidence: str, detail: str) -> dict:
        return {**_check("review", state, detail), "evidence": evidence}

    if given is None:
        return result(UNKNOWN, "absent", "nenhum relatório de revisão informado")
    sha = found["head_sha"]
    identity = given.get("identification") if isinstance(given, dict) else None
    identity = identity if isinstance(identity, dict) else {}
    reviewed = identity.get("head_sha")
    if reviewed != sha:
        return result(FAIL, "invalid", f"o relatório é do commit {str(reviewed)[:7]}, e não do {sha[:7]}")
    if identity.get("base_sha") not in (found["base_sha"], found["merge_base"]):
        return result(
            FAIL, "invalid", f"o relatório parte de {str(identity.get('base_sha'))[:7]}, e não da base da entrega"
        )
    if identity.get("prs") != found["prs"]:
        return result(FAIL, "invalid", f"o relatório é dos PRs {identity.get('prs')}, e não de {found['prs']}")
    if identity.get("mode") == "release-gate":
        return result(FAIL, "invalid", "um parecer do próprio gate não é uma revisão")
    try:
        examined = report.examine(given, repo)
    except Unavailable as error:
        return result(UNKNOWN, "insufficient", f"não foi possível conferir o relatório: {error}")
    problems = examined.problems + examined.verdict
    if problems:
        more = f" (e mais {len(problems) - 3})" if len(problems) > 3 else ""
        # Bem formado, mas o parecer passa da evidência: também reprova, e o motivo é outro.
        beyond = not examined.problems and examined.lacking and report.strongest(given) != "blocked"
        return result(FAIL, "insufficient" if beyond else "invalid", "; ".join(problems[:3]) + more)
    state = given["verdict"]["state"]
    if "blocked" in (state, report.strongest(given)):
        # Quem escreveu pode dizer "evidência insuficiente", mas um defeito grave confirmado continua bloqueando.
        return result(FAIL, "valid", f"parecer: {state}; os achados bloqueiam")
    if state == "insufficient_evidence":
        return result(UNKNOWN, "insufficient", "; ".join([f"parecer: {state}", *examined.lacking]))
    return result(OK, "valid", f"parecer: {state}, modo {identity['mode']}; leitura declarada, e não provada")
