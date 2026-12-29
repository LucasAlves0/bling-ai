"""O que uma instalação sem nenhuma configuração deixa ligado: nada que dependa de aceite."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
# O mesmo módulo que o Uvicorn inicia, em outro processo: sem o .env desta pasta e sem as variáveis do terminal.
LOOK = """
import json
from app.main import app
state = app.state
print(json.dumps({
    "assistente": state.assistant is not None,
    "produtos": state.product_source is not None,
    "anexos": state.attachments,
    "vendas ao vivo": state.pos.events,
    "sugestões": state.pos.offers,
    "avisos do navegador": state.pos.push,
    "recomendações aprendidas": state.pos.learned,
    "conexão com o Bling": state.bling_keys.newest > 0,
    "limite por origem": bool(state.access.origin_limit),
}))
"""


class DefaultInstallationTests(unittest.TestCase):
    def started(self, **environment: str) -> subprocess.CompletedProcess:
        system = {name: os.environ[name] for name in ("SYSTEMROOT", "PATH") if name in os.environ}
        with tempfile.TemporaryDirectory() as empty:
            return subprocess.run(  # noqa: S603
                [sys.executable, "-c", LOOK],
                cwd=empty,
                env={**system, "PYTHONPATH": str(ROOT), "PYTHONUTF8": "1", **environment},
                capture_output=True,
                encoding="utf-8",
                timeout=120,
            )

    def test_everything_that_waits_for_a_decision_is_off(self):
        done = self.started()
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        self.assertEqual({name for name, on in json.loads(done.stdout).items() if on}, set())

    def test_production_does_not_start_with_what_was_only_simulated(self):
        page = {
            "APP_ENV": "production",
            "ACCESS_PUBLIC_URL": "https://loja.example",
            "BLING_CALLBACK_URL": "https://loja.example/auth/bling/callback",
        }
        self.assertEqual(self.started(**page).returncode, 0)
        for name in ("PDV_EVENTS", "PDV_OFFERS", "PDV_LEARNED"):
            with self.subTest(name):
                done = self.started(**page, **{name: "true"})
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(name, done.stderr)


if __name__ == "__main__":
    unittest.main()
