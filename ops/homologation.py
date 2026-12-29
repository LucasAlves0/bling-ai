"""A aplicação em contêineres, neste computador e só com dados fictícios: python -m ops.homologation --help

`up` constrói a imagem, cria as senhas, prepara o banco e inicia tudo. `down` para e guarda os dados; `destroy` apaga
os dados deste ambiente, e de nenhum outro. `rehearse` ensaia a perda do servidor e a volta (ops/rehearsal.py), em um
ambiente próprio que nasce e morre com ele.

Não lê o .env nem alcança o banco de uso: o nome do projeto é fixo, e as senhas são sorteadas e ficam em .homologacao/.
"""

import argparse
import contextlib
import os
import secrets
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import psycopg
from dotenv import dotenv_values

from app.config import (
    AdminDatabase,
    DatabaseSettings,
    MigrationDatabase,
)
from app.database.engine import Database
from app.database.errors import DatabaseError, translate
from app.database.seed import SeedRefused, seed
from app.keyring import new_key
from app.runtime import run
from ops.provision import ROLES, provision
from ops.server import OpsError, Server

ROOT = Path(__file__).parents[1]
FILE = ROOT / "compose.homologation.yaml"
PROJECT = "teseu-homologacao"
IMAGE = "teseu-homologacao"
FOLDER = ROOT / ".homologacao"
PORTS = {"POSTGRES_PORT": 55442, "API_PORT": 8040, "MAIL_UI_PORT": 58035}
PASSWORDS = tuple(kind.credential_variable for kind in (AdminDatabase, *ROLES))
_WAIT_SECONDS = 180
# O que uma máquina de desenvolvimento pode ter definido e não pode entrar aqui.
_OURS = ("POSTGRES_", "ACCESS_", "BLING_", "PDV_", "CHAT_", "MAIL_", "ERASURE_", "BACKUP_", "OPENAI_", "COMPOSE_")
_OUR_NAMES = {"APP_ENV", "API_PORT", "TESEU_RELEASE"}


@dataclass(frozen=True)
class Environment:
    """Um conjunto de contêineres com nome, senhas e portas próprios. Todo comando só alcança este projeto."""

    project: str
    values: dict[str, str]  # vai inteiro para um arquivo só deste ambiente
    file: Path

    @classmethod
    def create(cls, project: str, folder: Path, ports: dict[str, int], database: str = "teseu_ficticio"):
        """Lê o que já existe, ou sorteia. Trocar a senha do administrador sem recriar o banco o deixaria trancado."""
        file = folder / "ambiente.env"
        if not file.exists():
            folder.mkdir(parents=True, exist_ok=True)
            values = {name: secrets.token_urlsafe(24) for name in PASSWORDS}
            values |= {"POSTGRES_USER": "teseu_admin", "POSTGRES_DB": database, "TESEU_RELEASE": "local"}
            values |= {name: str(port) for name, port in ports.items()} | {"ACCESS_FACTOR_KEYS": new_key(0)}
            with file.open("x", encoding="utf-8") as opened:
                opened.write("# Sorteado por ops.homologation, só para dados fictícios. Apague com `destroy`.\n")
                opened.writelines(f"{name}={value}\n" for name, value in values.items())
        return cls(project, dict(dotenv_values(file)), file)

    def with_values(self, **changes: str) -> "Environment":
        return Environment(self.project, self.values | changes, self.file)

    @property
    def secrets(self) -> list[str]:
        return [self.values[name] for name in PASSWORDS] + [self.values["ACCESS_FACTOR_KEYS"].partition(":")[2]]

    def settings[T: DatabaseSettings](self, kind: type[T], database: str | None = None) -> T:
        """Tudo explícito: uma variável do terminal ou o .env não mudam o servidor."""
        return kind(
            _env_file=None,
            APP_ENV="test",
            host="127.0.0.1",
            port=int(self.values["POSTGRES_PORT"]),
            db=database or self.values["POSTGRES_DB"],
            sslmode="prefer",
            pool_size=5,
            **({"user": self.values["POSTGRES_USER"]} if kind is AdminDatabase else {}),
            **{kind.credential_variable: self.values[kind.credential_variable]},
        )

    def server(self, kind: type[DatabaseSettings] = AdminDatabase) -> Server:
        return Server(self.settings(kind), self.project)

    def compose(self, *arguments: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        command = [_docker(), "compose", "-p", self.project, "-f", str(FILE), "--env-file", str(self.file)]
        clean = {
            name: value
            for name, value in os.environ.items()
            if not name.upper().startswith(_OURS) and name.upper() not in _OUR_NAMES
        }
        return _run([*command, "--profile", "*", *arguments], check, env=clean | self.values)

    # --- os passos -------------------------------------------------------------------------

    def start_database(self) -> None:
        self.compose("up", "--detach", "--wait", "--wait-timeout", str(_WAIT_SECONDS), "postgres", "mail")
        provision(self.server(), [self.settings(kind) for kind in ROLES])

    def migrate(self, *command: str) -> None:
        # O contêiner some ao terminar, e o log vai com ele: é aqui que se confere.
        if self._tells(self.compose("run", "--rm", "--no-deps", "migrate", *command)):
            raise OpsError("A migração escreveu uma senha ou chave.")

    def fill(self) -> int:
        async def create() -> int:
            database = Database(self.settings(MigrationDatabase))
            try:
                async with database.transaction() as session:
                    return await seed(session)
            finally:
                await database.close()

        return run(create())

    def start_application(self, *, check: bool = True, seconds: int = _WAIT_SECONDS) -> bool:
        """`--wait` só volta quando a API responde em /ready e o worker deu sinal."""
        done = self.compose(
            "up", "--detach", "--no-deps", "--wait", "--wait-timeout", str(seconds), "api", "worker", check=check
        )
        return done.returncode == 0

    def stop(self, *, erase: bool = False) -> None:
        self.compose("down", *(["--volumes"] if erase else []))

    def answer(self, path: str, method: str = "GET", **headers: str) -> int:
        """O código HTTP de quem chama deste computador, pela porta publicada."""
        address = f"http://127.0.0.1:{self.values['API_PORT']}{path}"
        request = urllib.request.Request(address, method=method, headers=headers)  # noqa: S310 (endereço fixo)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
                return response.status
        except urllib.error.HTTPError as refused:
            return refused.code
        except OSError:
            return 0

    def leaks(self, *services: str) -> list[str]:
        """Serviços cujo log tem alguma senha ou chave deste ambiente. Só o nome: o achado não se repete aqui."""
        found = []
        for service in services or ("postgres", "api", "worker", "mail"):
            log = self.compose("logs", "--no-color", service)
            if not (log.stdout + log.stderr).strip() and service != "mail":
                raise OpsError(f"O log de {service} veio vazio: não há o que conferir.")
            if self._tells(log):
                found.append(service)
        return found

    def _tells(self, done: subprocess.CompletedProcess[str]) -> bool:
        return any(secret in done.stdout + done.stderr for secret in self.secrets)


def _docker() -> str:
    if (docker := shutil.which("docker")) is None:
        raise OpsError("O Docker não foi encontrado.")
    return docker


def _run(command: list[str], check: bool = True, **options) -> subprocess.CompletedProcess[str]:
    # Sem shell: os argumentos chegam como estão. A saída não é mostrada, porque pode citar a configuração.
    done = subprocess.run(  # noqa: S603
        command, capture_output=True, encoding="utf-8", errors="replace", check=False, **options
    )
    if check and done.returncode:
        words = [one for one in command if one in ("build", "up", "run", "down", "logs", "ps", "rmi")]
        raise OpsError(f"O Docker falhou em {' '.join(words[:1]) or 'uma operação'} (código {done.returncode}).")
    return done


def build(release: str = "local", folder: Path = ROOT) -> None:
    _run([_docker(), "build", "--quiet", "--tag", f"{IMAGE}:{release}", str(folder)])


def up(place: Environment) -> None:
    build(place.values["TESEU_RELEASE"])
    place.start_database()
    place.migrate()
    created = place.fill()
    place.start_application()
    print(f"Pronto, com dados fictícios ({created} registros novos).")
    print(f"  Aplicação: http://teseu-homologacao.localhost:{place.values['API_PORT']}")
    print(f"  E-mails simulados: http://127.0.0.1:{place.values['MAIL_UI_PORT']}")


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ops.homologation", description="Homologação local e fictícia.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("up", help="constrói, prepara e inicia")
    commands.add_parser("status", help="mostra os serviços e a saúde de cada um")
    commands.add_parser("down", help="para e guarda os dados")
    commands.add_parser("destroy", help="para e apaga os dados fictícios deste ambiente")
    rehearse = commands.add_parser("rehearse", help="ensaia a perda do servidor e a recuperação, em outro ambiente")
    rehearse.add_argument("--no-build", action="store_true", help="usa a imagem que já existe")
    options = parser.parse_args(arguments)
    began = time.monotonic()
    try:
        if options.command == "rehearse":
            from ops import rehearsal  # noqa: PLC0415 (ele usa este módulo)

            if not options.no_build:
                build()
            rehearsal.rehearse()
        elif options.command == "up":
            up(Environment.create(PROJECT, FOLDER, PORTS))
        elif not (FOLDER / "ambiente.env").exists():
            raise OpsError("Não há ambiente de homologação. Crie com: python -m ops.homologation up")
        else:
            place = Environment.create(PROJECT, FOLDER, PORTS)
            if options.command == "status":
                print(place.compose("ps", "--all", "--format", "table {{.Service}}\t{{.Status}}").stdout.strip())
                return
            place.stop(erase=options.command == "destroy")
            if options.command == "destroy":
                place.file.unlink()
                with contextlib.suppress(OSError):  # outra coisa guardada ali fica
                    FOLDER.rmdir()
    except (OpsError, SeedRefused) as exc:
        raise SystemExit(str(exc)) from None
    except DatabaseError as exc:
        raise SystemExit(f"{exc} [{exc.diagnosis}]") from None
    except psycopg.Error as exc:
        error = translate(exc)
        raise SystemExit(f"{error} [{error.diagnosis}]") from None
    print(f"Concluído em {time.monotonic() - began:.0f} s.")


if __name__ == "__main__":
    main()
