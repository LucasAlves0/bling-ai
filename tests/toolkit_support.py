"""Um repositório Git descartável e um relatório válido, para os testes do toolkit (tools/teseu)."""

import subprocess
import tempfile
from pathlib import Path

ZERO = "0" * 40


_CONFIG = """[core]
	repositoryformatversion = 0
	autocrlf = false
[user]
	name = Pessoa Fictícia
	email = teste@example.invalid
[commit]
	gpgsign = false
[gc]
	auto = 0
"""


class Repository:
    """Um repositório só do teste, sem servidor e sem a configuração do Git de quem roda.

    Escrito à mão em vez de `git init` e `git config`: no Windows, cada processo do Git custa uma fração de segundo.
    """

    def __init__(self, case):
        folder = tempfile.TemporaryDirectory()
        (case.addClassCleanup if isinstance(case, type) else case.addCleanup)(folder.cleanup)
        self.path = Path(folder.name).resolve() / "repo"
        for name in ("objects", "refs/heads"):
            (self.path / ".git" / name).mkdir(parents=True)
        (self.path / ".git/HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (self.path / ".git/config").write_text(_CONFIG, encoding="utf-8")

    def git(self, *arguments: str) -> str:
        done = subprocess.run(  # noqa: S603
            ["git", *arguments],  # noqa: S607
            cwd=self.path,
            check=True,
            capture_output=True,
            encoding="utf-8",
        )
        return done.stdout.strip()

    def write(self, files: dict[str, str | None]) -> None:
        for name, text in files.items():
            target = self.path / name
            if text is None:
                target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8", newline="\n")

    def commit(self, files: dict[str, str | None], message="mudança") -> str:
        self.write(files)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")


def finding(**changes) -> dict:
    return {
        "id": "SEC-01",
        "title": "Leitura sem filtro de empresa",
        "severity": "high",
        "confidence": "high",
        "status": "confirmed",
        "category": "isolamento",
        "locations": [{"file": "app/x.py", "line": 2, "quote": "return rows"}],
        "root_cause": "A consulta não usa a empresa da sessão",
        "evidence": "A linha devolve todas as linhas",
        "impact": "Uma empresa lê dados de outra",
        "reproduction": "Duas empresas, uma linha em cada",
        "fix": "Filtrar pela empresa",
        "regression_test": "Duas empresas fictícias",
        "reported_by": ["security"],
        **changes,
    }


def review(head=ZERO, findings=(), state="favorable", **validation) -> dict:
    return {
        "identification": {
            "repository": "exemplo/teste",
            "base_sha": ZERO,
            "head_sha": head,
            "prs": [],
            "issues": [],
            "mode": "standard",
            "specialists": ["security"],
        },
        "findings": list(findings),
        "validation": {
            "ci": "aprovado",
            "tests_run": [],
            "tests_not_run": [],
            "deterministic": [],
            "limitations": [],
            "residual_risks": [],
            **validation,
        },
        "verdict": {"state": state, "reason": "Motivo"},
    }
