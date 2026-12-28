"""O que foi apagado depois de um backup, guardado fora dele: python -m ops.erasures --help

Restaurar um backup traz de volta a conversa que a pessoa apagou ontem. O diário de exclusões (a tabela `erasures`)
diz o que apagar de novo, mas ele se perde junto com o banco. `export` grava uma cópia cifrada, para guardar longe do
backup e da chave. Quem a aplica é `ops.quarantine release`, antes de o banco restaurado abrir para alguém.

O arquivo não tem texto, pessoa nem empresa: só identificadores sorteados e datas.
"""

import argparse
import json
import os
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.config import AdminDatabase, DatabaseConfigurationError, require_database_settings
from app.database.errors import translate
from app.keyring import new_key, parse_keys
from ops.server import OpsError, Server, add_project_option, connect

DEFAULT_FOLDER = Path("apagados")
LOCK_TIMEOUT = "10s"
_FORMAT = 1
_KINDS = frozenset({"conversation", "memory"})

# Uma lembrança corrigida continua existindo. Ela só é apagada se o texto restaurado é o de antes da correção.
_AGAIN = {
    "conversation": "DELETE FROM conversations c USING erasures e WHERE e.kind = 'conversation' AND e.target = c.id",
    "memory": "DELETE FROM chat_memories m USING erasures e WHERE e.kind = 'memory' AND e.target = m.id "
    "AND e.erased_at > coalesce(m.changed_at, m.created_at)",
}


@dataclass(frozen=True)
class Journal:
    id: uuid.UUID
    until: datetime  # nada do que foi apagado até aqui está de fora
    records: dict[tuple[str, uuid.UUID], datetime]


class ErasureSettings(BaseSettings):
    """A chave é só para isto, e não fica no backup nem com o arquivo."""

    keys: SecretStr = SecretStr("")

    model_config = SettingsConfigDict(
        env_prefix="ERASURE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
        hide_input_in_errors=True,
    )

    @field_validator("keys")
    @classmethod
    def _readable(cls, value: SecretStr) -> SecretStr:
        parse_keys(value.get_secret_value())
        return value


def load_keys(env_file: str | Path | None = ".env") -> Mapping[int, Fernet]:
    try:
        return parse_keys(ErasureSettings(_env_file=env_file).keys.get_secret_value())
    except ValidationError:
        raise OpsError("Configuração inválida: ERASURE_KEYS.") from None


def read(connection: psycopg.Connection) -> Journal | None:
    """O diário de um banco. None em um banco de antes dele."""
    if connection.execute("SELECT to_regclass('public.erasures')").fetchone()[0] is None:
        return None
    until = connection.execute("SELECT clock_timestamp()").fetchone()[0]
    rows = connection.execute("SELECT kind, target, erased_at FROM erasures").fetchall()
    ids = [target for kind, target, _ in rows if kind == "journal"]
    records = {(kind, target): at for kind, target, at in rows if kind != "journal"}
    return Journal(ids[0], until, records) if len(ids) == 1 else None


def export(server: Server, folder: Path, keys: Mapping[int, Fernet]) -> tuple[Path, int]:
    if not keys:
        raise OpsError("Defina ERASURE_KEYS. Para gerar: python -m ops.erasures new-key")
    with connect(server.settings) as connection:
        # Espera as exclusões em andamento e segura as novas: `until` não deixa nenhuma para trás.
        connection.execute("SELECT set_config('lock_timeout', %s, true)", [LOCK_TIMEOUT])
        connection.execute("LOCK TABLE erasures IN SHARE MODE")
        found = read(connection)
    if found is None:
        raise OpsError("Este banco não tem um diário de exclusões válido.")
    content = {
        "formato": _FORMAT,
        "diario": str(found.id),
        "ate": found.until.isoformat(),
        "registros": [[kind, str(target), at.isoformat()] for (kind, target), at in sorted(found.records.items())],
    }
    version = max(keys)
    sealed = keys[version].encrypt(json.dumps(content).encode())
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"apagados_{datetime.now(UTC):%Y%m%dT%H%M%S}_{uuid.uuid4().hex[:8]}.cifrado"
    partial = path.with_suffix(".parcial")
    try:
        with partial.open("xb") as file:
            file.write(sealed)
            file.flush()
            os.fsync(file.fileno())
        partial.rename(path)  # ou o arquivo inteiro, ou nenhum
    finally:
        partial.unlink(missing_ok=True)
    return path, len(found.records)


def open_file(path: Path, keys: Mapping[int, Fernet]) -> Journal:
    """A cifra também prova que o arquivo é desta instalação e não foi alterado."""
    try:
        sealed = path.read_bytes()
    except OSError:
        raise OpsError("O arquivo de exclusões não pôde ser lido.") from None
    for key in keys.values():
        try:
            content = json.loads(key.decrypt(sealed))
        except InvalidToken:
            continue
        try:
            if content["formato"] != _FORMAT:
                break
            records = {
                (kind, uuid.UUID(target)): datetime.fromisoformat(at) for kind, target, at in content["registros"]
            }
            if {kind for kind, _ in records} <= _KINDS:
                return Journal(uuid.UUID(content["diario"]), datetime.fromisoformat(content["ate"]), records)
        except (KeyError, TypeError, ValueError):
            pass
        break
    raise OpsError("O arquivo de exclusões foi alterado, é de outra versão ou não abre com ERASURE_KEYS.")


def kept(connection: psycopg.Connection) -> tuple[int, int]:
    """Quantas conversas e lembranças o banco tem. Sem nenhuma, não há o que apagar de novo."""
    return connection.execute(
        "SELECT (SELECT count(*) FROM conversations), (SELECT count(*) FROM chat_memories)"
    ).fetchone()


def erase_again(connection: psycopg.Connection, journal: Journal) -> tuple[int, int]:
    """Apaga o que já tinha sido apagado, e confere. Na transação de quem chama, com o banco ainda fechado."""
    with connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO erasures (kind, target, erased_at) VALUES (%s, %s, %s) ON CONFLICT (kind, target) "
            "DO UPDATE SET erased_at = greatest(erasures.erased_at, excluded.erased_at)",
            [(kind, target, at) for (kind, target), at in journal.records.items()],
        )
    memories = connection.execute(_AGAIN["memory"]).rowcount
    conversations = connection.execute(_AGAIN["conversation"]).rowcount
    if any(connection.execute(statement).rowcount for statement in _AGAIN.values()):
        raise OpsError("Ainda há dados que já tinham sido apagados.")
    return conversations, memories


def forget_everything(connection: psycopg.Connection) -> tuple[int, int]:
    """Sem como saber o que tinha sido apagado, nada fica."""
    memories = connection.execute("DELETE FROM chat_memories").rowcount
    return connection.execute("DELETE FROM conversations").rowcount, memories


def begin_again(connection: psycopg.Connection) -> None:
    """Um diário novo: o deste banco pode ter um buraco, e não serve mais aos backups de antes."""
    connection.execute("DELETE FROM erasures WHERE kind = 'journal'")
    connection.execute("INSERT INTO erasures VALUES ('journal', gen_random_uuid(), clock_timestamp())")


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ops.erasures", description="Diário do que foi apagado.")
    add_project_option(parser)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("new-key", help="gera uma chave; não grava nada")
    exporting = commands.add_parser("export", help="grava uma cópia cifrada, para guardar longe do backup")
    exporting.add_argument("--folder", type=Path, default=DEFAULT_FOLDER)
    checking = commands.add_parser("check", help="confere se um arquivo abre com a chave configurada")
    checking.add_argument("file", type=Path)
    options = parser.parse_args(arguments)
    try:
        keys = load_keys()
        if options.command == "new-key":
            print(new_key(max(keys, default=0)))
        elif options.command == "check":
            found = open_file(options.file, keys)
            print(f"O arquivo abre. {len(found.records)} exclusões, até {found.until:%d/%m/%Y %H:%M} UTC.")
        else:
            path, total = export(
                Server(require_database_settings(AdminDatabase), options.project), options.folder, keys
            )
            print(f"{total} exclusões gravadas em {path}, sem nenhum texto. Guarde longe do backup e da chave.")
    except (DatabaseConfigurationError, OpsError) as exc:
        raise SystemExit(str(exc)) from None
    except psycopg.Error as exc:
        error = translate(exc)
        raise SystemExit(f"{error} [{error.diagnosis}]") from None
    except OSError as exc:
        raise SystemExit(f"Falha ao gravar o arquivo ({type(exc).__name__}).") from None


if __name__ == "__main__":
    main()
