"""A cópia de um backup para guardar em outro lugar, cifrada: python -m ops.offsite --help

`seal` junta os dois arquivos do backup em um só, cifrado e autenticado. `open` devolve a pasta que `ops.backup
restore` lê. A chave é só para isto, e não fica com a cópia nem com o backup: quem achar o arquivo não o abre, e quem
perder a chave também não.

A cifra é AES-256-GCM em blocos, com uma chave por arquivo. O número de cada bloco e a marca do último entram na
cifra: trocar a ordem, cortar o fim ou juntar pedaços de dois arquivos é recusado, como qualquer bit alterado.
"""

import argparse
import base64
import json
import os
import struct
import uuid
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from pydantic import SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.config import (
    AccessConfigurationError,
    BlingConfigurationError,
    load_access_settings,
    load_bling_settings,
)
from app.keyring import new_key, read_keys
from ops import backup
from ops.erasures import ErasureSettings
from ops.server import OpsError

SUFFIX = ".selado"
_MAGIC = b"TESEU-COPIA-1\n"
_HEADER = struct.Struct(">H32s")  # a versão da chave e o sal, que faz a chave de cada arquivo ser outra
_BLOCK = 1024 * 1024
_TAG = 16
_LENGTH = struct.Struct(">Q")
_MAX_MANIFEST = 64 * 1024 * 1024
_BROKEN = "A cópia foi alterada, está incompleta ou não abre com BACKUP_COPY_KEYS. Nada foi gravado."


class CopySettings(BaseSettings):
    """A chave é só para isto. Ela não fica no backup, na cópia nem com o diário de exclusões."""

    copy_keys: SecretStr = SecretStr("")

    model_config = SettingsConfigDict(
        env_prefix="BACKUP_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
        hide_input_in_errors=True,
    )

    @field_validator("copy_keys")
    @classmethod
    def _readable(cls, value: SecretStr) -> SecretStr:
        read_keys(value.get_secret_value())
        return value


def load_keys(env_file: str | Path | None = ".env") -> dict[int, bytes]:
    """Cada chave tem um uso: a mesma em dois lugares faria perder uma abrir os dois."""
    try:
        mine = read_keys(CopySettings(_env_file=env_file).copy_keys.get_secret_value())
        others = (
            ErasureSettings(_env_file=env_file).keys,
            load_access_settings(env_file).factor_keys,
            load_bling_settings(env_file).token_keys,
        )
    except (ValidationError, AccessConfigurationError, BlingConfigurationError):
        raise OpsError(
            "Configuração inválida: BACKUP_COPY_KEYS, ERASURE_KEYS, ACCESS_FACTOR_KEYS ou BLING_TOKEN_KEYS."
        ) from None
    if set(mine.values()) & {key for text in others for key in read_keys(text.get_secret_value()).values()}:
        raise OpsError("BACKUP_COPY_KEYS não pode repetir a chave de outro uso.")
    return {version: base64.urlsafe_b64decode(key) for version, key in mine.items()}


def _cipher(key: bytes, header: bytes) -> AESGCM:
    salt = _HEADER.unpack(header)[1]
    return AESGCM(HKDF(hashes.SHA256(), 32, salt, _MAGIC).derive(key))


def _nonce(number: int, last: bool) -> bytes:
    return number.to_bytes(11, "big") + bytes([last])


def _blocks(source: BinaryIO, size: int) -> Iterator[tuple[int, bool, bytes]]:
    """Cada bloco com o número e se é o último. Um conteúdo vazio ainda tem um bloco."""
    number, block = 0, _full(source, size)
    while True:
        following = _full(source, size)
        yield number, not following, block
        if not following:
            return
        number, block = number + 1, following


def _full(source: BinaryIO, size: int) -> bytes:
    """`read` pode devolver menos do que o pedido antes do fim."""
    parts = bytearray()
    while len(parts) < size and (part := source.read(size - len(parts))):
        parts += part
    return bytes(parts)


class _Joined:
    """O tamanho do manifesto, o manifesto e os dados, lidos como um arquivo só."""

    def __init__(self, manifest: bytes, dump: BinaryIO) -> None:
        self._start, self._dump = _LENGTH.pack(len(manifest)) + manifest, dump

    def read(self, size: int) -> bytes:
        if self._start:
            part, self._start = self._start[:size], self._start[size:]
            return part
        return self._dump.read(size)


def seal(path: Path, folder: Path, keys: Mapping[int, bytes]) -> Path:
    """Cifra um backup conferido. O arquivo só aparece quando está completo e já foi relido."""
    if not keys:
        raise OpsError("Defina BACKUP_COPY_KEYS. Para gerar: python -m ops.offsite new-key")
    backup.read_manifest(path)
    if folder.resolve().is_relative_to(path.resolve().parent):
        raise OpsError("Escolha outro lugar: uma cópia ao lado do backup se perde junto com ele.")
    folder.mkdir(parents=True, exist_ok=True)
    final = folder / f"{path.name}{SUFFIX}"
    if final.exists():
        raise OpsError(f"{final} já existe. Nada foi alterado.")
    partial = folder / f".parcial-{uuid.uuid4().hex}"
    version = max(keys)
    header = _HEADER.pack(version, os.urandom(32))
    cipher = _cipher(keys[version], header)
    try:
        with (path / backup.DUMP).open("rb") as dump, partial.open("xb") as file:
            file.write(_MAGIC + header)
            manifest = (path / backup.MANIFEST).read_bytes()
            for number, last, block in _blocks(_Joined(manifest, dump), _BLOCK):
                file.write(cipher.encrypt(_nonce(number, last), block, _MAGIC + header))
            file.flush()
            os.fsync(file.fileno())
        for _ in _opened(partial, keys):  # relê o que foi gravado: uma cópia que não abre não é uma cópia
            pass
        partial.rename(final)  # o nome do backup tem uma parte sorteada: nenhum outro o usa
    finally:
        partial.unlink(missing_ok=True)
    return final


def _opened(path: Path, keys: Mapping[int, bytes]) -> Iterator[bytes]:
    """O conteúdo, bloco a bloco. Quem chama só pode aproveitar algo depois de ler até o fim, sem erro."""
    with path.open("rb") as file:
        start = _full(file, len(_MAGIC) + _HEADER.size)
        header = start[len(_MAGIC) :]
        if not start.startswith(_MAGIC) or len(header) != _HEADER.size:
            raise OpsError(_BROKEN)
        key = keys.get(_HEADER.unpack(header)[0])
        if key is None:
            raise OpsError(_BROKEN)
        cipher = _cipher(key, header)
        for number, last, block in _blocks(file, _BLOCK + _TAG):
            try:
                yield cipher.decrypt(_nonce(number, last), block, start)
            except (InvalidTag, ValueError):
                raise OpsError(_BROKEN) from None


def _split(blocks: Iterator[bytes], manifest: BinaryIO, dump: BinaryIO) -> None:
    waiting = bytearray()
    length = None
    for block in blocks:
        waiting += block
        if length is None and len(waiting) >= _LENGTH.size:
            length = _LENGTH.unpack_from(waiting)[0]
            del waiting[: _LENGTH.size]
            if length > _MAX_MANIFEST:
                raise OpsError(_BROKEN)
        if length is not None and length <= len(waiting):
            manifest.write(waiting[:length])
            dump.write(waiting[length:])
            waiting, length = bytearray(), 0
    if length != 0 or waiting:
        raise OpsError(_BROKEN)


def open_copy(path: Path, folder: Path, keys: Mapping[int, bytes]) -> Path:
    """Devolve a pasta do backup. Ela só aparece depois de tudo conferido, pela cifra e pelo próprio manifesto."""
    if not keys:
        raise OpsError("Defina BACKUP_COPY_KEYS com a chave que cifrou a cópia.")
    if not path.is_file() or path.suffix != SUFFIX:
        raise OpsError(f"Informe um arquivo {SUFFIX}, feito por ops.offsite seal.")
    final = folder / path.stem
    if final.exists():
        raise OpsError(f"{final} já existe. Nada foi alterado.")
    with backup.private_folder(folder) as partial:
        with (partial / backup.MANIFEST).open("xb") as manifest, (partial / backup.DUMP).open("xb") as dump:
            _split(_opened(path, keys), manifest, dump)
            for file in (manifest, dump):
                file.flush()
                os.fsync(file.fileno())
        backup.read_manifest(partial)
        partial.rename(final)
    return final


def check(path: Path, keys: Mapping[int, bytes]) -> dict:
    """Lê a cópia inteira, sem gravar os dados em lugar nenhum. Devolve o que o manifesto diz dela."""
    size, start = 0, bytearray()
    for block in _opened(path, keys):
        size += len(block)
        if len(start) < _LENGTH.size or len(start) < _LENGTH.size + _LENGTH.unpack_from(start)[0]:
            start += block
    try:
        length = _LENGTH.unpack_from(start)[0]
        manifest = json.loads(start[_LENGTH.size : _LENGTH.size + length])
        return {"criado_em": manifest["criado_em"], "tabelas": len(manifest["conteudo"]["tabelas"]), "bytes": size}
    except (struct.error, ValueError, KeyError, TypeError):
        raise OpsError(_BROKEN) from None


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ops.offsite", description="Cópia cifrada de um backup.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("new-key", help="gera uma chave; não grava nada")
    sealing = commands.add_parser("seal", help="cifra um backup em um arquivo, em outro lugar")
    sealing.add_argument("backup", type=Path, help="pasta criada por ops.backup create")
    sealing.add_argument("--to", type=Path, required=True, metavar="PASTA", help="fora da pasta dos backups")
    checking = commands.add_parser("check", help="confere se uma cópia abre, sem gravar os dados")
    checking.add_argument("file", type=Path)
    opening = commands.add_parser("open", help="devolve a pasta do backup, para ops.backup restore")
    opening.add_argument("file", type=Path)
    opening.add_argument("--to", type=Path, required=True, metavar="PASTA")
    options = parser.parse_args(arguments)
    try:
        keys = load_keys()
        if options.command == "new-key":
            print(new_key(max(keys, default=0)))
        elif options.command == "seal":
            path = seal(options.backup, options.to, keys)
            print(f"Cópia cifrada em {path}. Guarde a chave em outro lugar: sem ela, a cópia não abre.")
        elif options.command == "check":
            found = check(options.file, keys)
            print(f"A cópia abre. Backup de {found['criado_em']}, com {found['tabelas']} tabelas.")
        else:
            path = open_copy(options.file, options.to, keys)
            print(f"Backup em {path}, sem cifra. Apague a pasta depois de restaurar.")
    except OpsError as exc:
        raise SystemExit(str(exc)) from None
    except OSError as exc:
        raise SystemExit(f"Falha ao ler ou gravar os arquivos ({type(exc).__name__}).") from None


if __name__ == "__main__":
    main()
