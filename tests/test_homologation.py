"""O que a homologação local promete antes de iniciar qualquer contêiner. O ensaio inteiro está em ops/rehearsal.py."""

import re
import unittest
from importlib import metadata
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import psycopg
import yaml
from packaging.requirements import Requirement

from app.config import AdminDatabase, ApiDatabase
from app.jobs import alive
from ops import homologation, rehearsal
from ops.homologation import PASSWORDS, PORTS, ROOT, Environment
from ops.server import OpsError

PASSWORD = "senha-ficticia"  # noqa: S105


class Loader(yaml.SafeLoader):
    """O YAML com as duas marcas do Compose: `!override` troca a lista, e `!reset` a esvazia."""


Loader.add_constructor("!override", lambda loader, node: loader.construct_sequence(node))
Loader.add_constructor("!reset", lambda loader, node: loader.construct_sequence(node))


def services() -> dict[str, dict]:
    text = (ROOT / "compose.homologation.yaml").read_text(encoding="utf-8")
    return yaml.load(text, Loader)["services"]  # noqa: S506 (derivado do SafeLoader)


def name_of(package: str) -> str:
    return re.sub(r"[-_.]+", "-", package).lower()


class RecipeTests(unittest.TestCase):
    def test_everything_the_image_installs_is_pinned(self):
        """Uma dependência de outra, fora do arquivo, mudaria de versão sozinha e o CI não a auditaria."""
        lines = (ROOT / "requirements.txt").read_text(encoding="utf-8-sig").split()
        self.assertEqual([line for line in lines if not re.fullmatch(r"[\w.-]+==[\w.]+", line)], [])
        pinned = {name_of(line.partition("==")[0]) for line in lines}
        missing = {
            (package, name_of(needed.name))
            for package in pinned
            for needed in map(Requirement, self.needs(package))
            if (needed.marker is None or needed.marker.evaluate({"extra": "", "sys_platform": "linux"}))
            and name_of(needed.name) not in pinned
        }
        self.assertEqual(missing, set())

    def needs(self, package: str) -> list[str]:
        try:
            return metadata.requires(package) or []
        except metadata.PackageNotFoundError:
            return []  # só de outro sistema

    def test_the_image_takes_only_what_is_listed_and_runs_without_privileges(self):
        ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        rules = [line for line in ignored if line and not line.startswith("#")]
        self.assertEqual(rules[0], "*")
        self.assertEqual(
            {one for one in rules if one.startswith("!")}, {"!requirements.txt", "!pyproject.toml", "!app"}
        )
        self.assertGreater(rules.index("**/.env*"), rules.index("!app"))  # a última que combina é a que vale
        recipe = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        for base in re.findall(r"^FROM (\S+)", recipe, re.M):
            self.assertRegex(base, r":\d+\.\d+\.\d+-\S+@sha256:[0-9a-f]{64}$")
        self.assertEqual(re.findall(r"^USER (\S+)", recipe, re.M), ["10001:10001"])
        self.assertNotRegex(recipe, r"(?i)^(?:ENV|ARG).*(?:PASSWORD|KEY|TOKEN)")

    def test_only_this_machine_reaches_it_and_nothing_has_a_default_password(self):
        found = services()
        published = [port for service in found.values() for port in service.get("ports", [])]
        self.assertEqual(len(published), 3)
        self.assertTrue(all(port.startswith("127.0.0.1:") for port in published), published)
        text = (ROOT / "compose.homologation.yaml").read_text(encoding="utf-8")
        self.assertNotIn(":-", text)  # `${NOME:-valor}` seria um padrão silencioso

    def test_each_service_only_has_its_own_password(self):
        found = services()
        for name, only in (("migrate", "MIGRATION"), ("api", "API"), ("worker", "WORKER")):
            with self.subTest(name):
                environment = found[name]["environment"]
                passwords = [one for one in environment if "PASSWORD" in one]
                self.assertEqual(passwords, [f"POSTGRES_{only}_PASSWORD"])
                self.assertEqual("ACCESS_FACTOR_KEYS" in environment, name == "api")
                self.assertFalse([one for one in environment if one.startswith(("BLING_", "OPENAI_", "PDV_"))])
                self.assertEqual((found[name]["read_only"], found[name]["cap_drop"]), (True, ["ALL"]))
        self.assertTrue(all(found[name]["profiles"] for name in ("migrate", "api", "worker")))
        # Todos chegam ao banco por 127.0.0.1, de onde a imagem oficial não pediria senha.
        self.assertIn("scram", found["postgres"]["environment"]["POSTGRES_INITDB_ARGS"])


class EnvironmentTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "ambiente"
        self.place = Environment.create("teseu-ficticio", self.folder, PORTS)

    def test_passwords_are_drawn_once_and_kept(self):
        self.assertEqual(len({self.place.values[name] for name in PASSWORDS}), len(PASSWORDS))
        self.assertTrue(all(len(self.place.values[name]) >= 32 for name in PASSWORDS))
        again = Environment.create("teseu-ficticio", self.folder, PORTS)
        self.assertEqual(again, self.place)  # outra senha trancaria o banco que já existe
        other = Environment.create("teseu-ficticio", self.folder.with_name("outro"), PORTS)
        self.assertFalse(set(other.secrets) & set(self.place.secrets))

    def test_the_terminal_does_not_choose_the_server(self):
        mine = {
            "POSTGRES_HOST": "banco.example",
            "POSTGRES_PORT": "5433",
            "POSTGRES_DB": "bling_ai",
            "APP_ENV": "production",
        }
        with patch.dict("os.environ", {**mine, "POSTGRES_API_PASSWORD": PASSWORD, "POSTGRES_USER": "outro"}):
            settings = self.place.settings(ApiDatabase)
            self.assertEqual((settings.host, settings.port, settings.db), ("127.0.0.1", 55442, "teseu_ficticio"))
            self.assertEqual(settings.password.get_secret_value(), self.place.values["POSTGRES_API_PASSWORD"])
            self.assertEqual(self.place.settings(AdminDatabase).username, "teseu_admin")

    def test_docker_only_sees_this_project_and_its_values(self):
        ran = MagicMock(return_value=SimpleNamespace(returncode=0, stdout="", stderr=""))
        mine = {"POSTGRES_PASSWORD": PASSWORD, "COMPOSE_PROJECT_NAME": "bling-ai", "OPENAI_API_KEY": PASSWORD}
        with patch.dict("os.environ", mine), patch.object(homologation.subprocess, "run", ran):
            self.place.stop(erase=True)
        command, environment = ran.call_args.args[0], ran.call_args.kwargs["env"]
        self.assertEqual(command[command.index("-p") + 1], "teseu-ficticio")
        self.assertEqual(command[command.index("--env-file") + 1], str(self.place.file))  # nunca o .env da pasta
        self.assertEqual(command[-2:], ["down", "--volumes"])
        self.assertNotIn(PASSWORD, environment.values())
        self.assertNotIn("COMPOSE_PROJECT_NAME", environment)

    def test_a_failure_does_not_repeat_what_docker_said(self):
        failed = SimpleNamespace(returncode=1, stdout="", stderr=PASSWORD)
        with patch.object(homologation.subprocess, "run", return_value=failed):
            with self.assertRaisesRegex(OpsError, "falhou em up") as raised:
                self.place.start_application()
            self.assertFalse(self.place.start_application(check=False))
        self.assertNotIn(PASSWORD, str(raised.exception))

    def test_a_password_in_a_log_is_found_and_not_repeated(self):
        def said(*arguments: str) -> SimpleNamespace:
            return SimpleNamespace(stdout=self.place.secrets[-1] if "worker" in arguments else "iniciado", stderr="")

        with patch.object(Environment, "compose", side_effect=said):
            self.assertEqual(self.place.leaks(), ["worker"])

    def test_a_log_that_could_not_be_read_is_not_a_clean_one(self):
        for done, reason in ((SimpleNamespace(returncode=1, stdout="", stderr=""), "falhou em logs"),
                             (SimpleNamespace(returncode=0, stdout=" ", stderr=""), "veio vazio")):  # fmt: skip
            with (
                self.subTest(reason),
                patch.object(homologation.subprocess, "run", return_value=done),
                self.assertRaisesRegex(OpsError, reason),
            ):
                self.place.leaks()

    def test_the_migration_is_heard_before_its_container_goes_away(self):
        said = SimpleNamespace(returncode=0, stdout="", stderr=f"senha {self.place.secrets[0]}")
        with (
            patch.object(homologation.subprocess, "run", return_value=said),
            self.assertRaisesRegex(OpsError, "escreveu uma senha") as raised,
        ):
            self.place.migrate()
        self.assertNotIn(self.place.secrets[0], str(raised.exception))

    def test_commands_without_an_environment_touch_nothing(self):
        for command in ("status", "down", "destroy"):
            with (
                self.subTest(command),
                patch.object(homologation, "FOLDER", self.folder / "nada"),
                patch.object(homologation, "_run") as ran,
                self.assertRaisesRegex(SystemExit, "Não há ambiente"),
            ):
                homologation.main([command])
            ran.assert_not_called()

    def test_the_rehearsal_stops_at_the_first_broken_promise(self):
        with self.assertRaisesRegex(OpsError, "O ensaio falhou: a cópia não abriu"):
            rehearsal.must(False, "a cópia não abriu")

    def test_the_number_of_the_version_does_not_prove_that_the_structure_went_back(self):
        before = {"tabelas": {"public.alembic_version": 1}, "estrutura": {"colunas": {"a": "1"}}}
        with self.assertRaisesRegex(OpsError, "não mudou a estrutura"):
            rehearsal._went_back(before, before | {"tabelas": {"public.alembic_version": 2}})
        rehearsal._went_back(before, before | {"estrutura": {"colunas": {}}})


class AliveTests(unittest.TestCase):
    def ask(self, **connect) -> str | None:
        with (
            patch.dict("os.environ", {"POSTGRES_WORKER_PASSWORD": PASSWORD, "APP_ENV": "test"}),
            patch.object(alive.psycopg, "connect", **connect),
        ):
            try:
                return alive.main()
            except SystemExit as stopped:
                return str(stopped)

    def answering(self, value: bool) -> MagicMock:
        connection = MagicMock()
        connection.__enter__.return_value.execute.return_value.fetchone.return_value = (value,)
        return connection

    def test_silence_and_a_missing_database_are_failures(self):
        self.assertIsNone(self.ask(return_value=self.answering(True)))
        self.assertIn("Nenhum worker deu sinal", self.ask(return_value=self.answering(False)))
        said = self.ask(side_effect=psycopg.OperationalError(f"senha {PASSWORD}"))
        self.assertIn("Sem resposta do banco", said)
        self.assertNotIn(PASSWORD, said)


if __name__ == "__main__":
    unittest.main()
