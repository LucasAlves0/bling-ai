"""Um lote pequeno do catálogo do Bling para a base de conhecimento: python -m ops.catalog_lot --help

Lê, pela conexão que a empresa já tem, só os produtos escolhidos, e grava o arquivo que a base importa. Só consulta.
Preço, custo, estoque e fornecedor podem vir na resposta do Bling: são descartados na memória e nunca gravados.
A empresa e a unidade do arquivo são os IDs delas no Teseu, conferidos com a conexão e com o depósito vinculado.
Fica fechado até `BLING_READS` ter `cadastro`, o que só Lucas autoriza (DT-49, docs/BLING_MODULES.md).
"""

import argparse
import asyncio
import hashlib
import json
import os
import sys
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg

from app.access.context import SERVICE, Identity
from app.access.permissions import AccessDenied, Permission
from app.bling_mcp import BlingReading, accepted_scopes
from app.config import (
    AccessConfigurationError,
    BlingConfigurationError,
    DatabaseConfigurationError,
    MigrationDatabase,
    WorkerDatabase,
    load_access_settings,
    load_bling_settings,
    require_database_settings,
)
from app.database.engine import Database
from app.database.errors import DatabaseError
from app.erp.coverage import Data
from app.erp.reader import ErpReader
from app.log_safety import install_sdk_log_redaction
from app.pos.worker import service_connections
from app.sales_service import QueryFailed, bling_errors
from ops.server import OpsError, Server, add_project_option, connect

MOST = 30
SCHEMA = "teseu-kb/bling-catalog@2"
EVERY_STATE = 5  # sem isto, o Bling lista só os "últimos incluídos"
_STATES = {"A": "ativo", "I": "inativo"}
_TOOLS = frozenset({"listProducts", "getProduct", "listProductCategories"})
# O cadastro do Bling é da conta inteira. O que prova que a unidade é desta conta é um depósito que alguém vinculou a
# ela nesta mesma conexão.
_PLACE = """
SELECT c.generation, c.scopes FROM bling_connections c
JOIN companies o ON o.id = c.company_id AND o.deactivated_at IS NULL
JOIN units u ON u.company_id = c.company_id AND u.id = %s AND u.deactivated_at IS NULL
WHERE c.company_id = %s AND c.connector = 'bling_mcp' AND c.status = 'active' AND EXISTS (
    SELECT FROM bling_deposit_links k
    WHERE k.company_id = c.company_id AND k.connector = c.connector AND k.unit_id = u.id AND k.ended_at IS NULL
      AND bling_link_holds(k.company_id, k.connector, k.generation, k.account_id))
"""


@dataclass(frozen=True)
class Place:
    """De onde sai o lote, como o banco disse agora."""

    company: uuid.UUID
    unit: uuid.UUID
    generation: int
    scopes: frozenset[str]


def place_of(connection: psycopg.Connection, company: uuid.UUID, unit: uuid.UUID, accepted: frozenset[str]) -> Place:
    found = connection.execute(_PLACE, [unit, company]).fetchone()
    if found is None:
        raise OpsError(
            "A empresa precisa estar conectada ao Bling, e a unidade, ativa e com um depósito vinculado nesta conexão."
        )
    place = Place(company, unit, found[0], frozenset(found[1]))
    if "bling:read" not in place.scopes or place.scopes - accepted:
        raise OpsError("As permissões que a conexão tem no Bling não são as que BLING_SCOPE aceita.")
    return place


async def take(bling: BlingReading, codes: Sequence[str]) -> tuple[list[dict[str, str]], Counter[str]]:
    """Os produtos no formato da base, e quantos ficaram de fora ou incompletos, por motivo."""
    if missing := _TOOLS - bling.tools:
        raise OpsError(f"O tipo de dado “cadastro” não está ligado: falta {', '.join(sorted(missing))}.")
    reader = ErpReader({Permission.VIEW_STOCK})
    counted: Counter[str] = Counter()
    found = await reader.every(bling, "/produtos", most=2, criterio=EVERY_STATE, codigos=list(codes))
    if found.gap or any(one.get("codigo") not in codes or not one.get("id") for one in found.rows):
        raise OpsError("O Bling não devolveu só os produtos pedidos. Nada foi gravado.")
    times = Counter(one["codigo"] for one in found.rows)
    counted["não encontrado"] = len(set(codes) - times.keys())
    # O Bling deixa dois produtos com o mesmo código. Escolher um deles seria adivinhar.
    counted["código de mais de um produto"] = sum(many > 1 for many in times.values())
    named = await reader.every(bling, "/categorias/produtos")
    if named.gap:
        raise OpsError("A lista de categorias não veio inteira. Nada foi gravado.")
    names = {one["id"]: one.get("descricao") for one in named.rows}
    lot = []
    for one in found.rows:
        if times[one["codigo"]] > 1:
            continue
        whole = await reader.one(bling, "/produtos/{idProduto}", idProduto=one["id"])
        if (str(whole.get("id")), whole.get("codigo")) != (str(one["id"]), one["codigo"]):
            raise OpsError("O detalhe de um produto não é o do produto escolhido. Nada foi gravado.")
        product = _kept(whole, names)
        if product is None:
            counted["sem nome, código ou situação"] += 1
            continue
        for field in ("marca", "categoria_comercial"):
            counted[f"sem {field.partition('_')[0]}"] += field not in product
        lot.append(product)
    return sorted(lot, key=lambda one: (one["sku"], one["bling_product_id"])), +counted


def _kept(row: dict[str, Any], categories: dict[Any, Any]) -> dict[str, str] | None:
    """Só o que a base aceita. O código do fabricante não vem: o do fornecedor é outro, e trocá-los enganaria."""
    category = row.get("categoria") or {}
    wanted = {
        "bling_product_id": row.get("id"),
        "sku": row.get("codigo"),
        "titulo_higienizado": row.get("nome"),
        "marca": row.get("marca"),
        "categoria_comercial": categories.get(category.get("id")),
        "gtin": row.get("gtin"),
        "ncm": (row.get("tributacao") or {}).get("ncm"),
        "situacao": _STATES.get(str(row.get("situacao"))),
    }
    kept = {name: str(value) for name, value in wanted.items() if value not in (None, "")}
    needed = {"bling_product_id", "sku", "titulo_higienizado", "situacao"}
    return kept if needed <= kept.keys() else None


def document(lot: Sequence[dict[str, str]], place: Place, at: datetime) -> bytes:
    owner = {"company": str(place.company), "unit": str(place.unit)}
    whole = {"schema": SCHEMA, **owner, "exported_at": at.isoformat(), "products": list(lot)}
    return _json(whole)


def trail(written: bytes, asked: int, kept: int, counted: Counter[str], place: Place, at: datetime) -> bytes:
    """O que aconteceu, sem nenhum produto: fica ao lado do arquivo e prova qual ele é."""
    return _json(
        {
            "exported_at": at.isoformat(),
            "company": str(place.company),
            "unit": str(place.unit),
            "connection_generation": place.generation,
            "scopes": sorted(place.scopes),
            "asked": asked,
            "kept": kept,
            "left_out_or_incomplete": dict(counted),
            "sha256": hashlib.sha256(written).hexdigest(),
        }
    )


def _json(whole: dict[str, Any]) -> bytes:
    return (json.dumps(whole, ensure_ascii=False, indent=2) + "\n").encode()


def save(place: Path, content: bytes) -> None:
    """O arquivo aparece inteiro ou não aparece, e nunca no lugar de outro, mesmo com dois comandos ao mesmo tempo."""
    draft = place.with_name(f".{place.name}.{uuid.uuid4().hex}")
    try:
        with os.fdopen(
            os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600), "wb"
        ) as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.link(draft, place)  # ao contrário de renomear, falha em qualquer sistema se já houver um
    except FileExistsError:
        raise OpsError("O arquivo já existe. Nada foi gravado.") from None
    except OSError:
        raise OpsError("Não foi possível gravar nesta pasta. Use uma do próprio computador.") from None
    finally:
        draft.unlink(missing_ok=True)


def trail_of(place: Path) -> Path:
    return place.with_name(f"{place.name}.trilha.json")


def chosen(path: Path) -> list[str]:
    try:
        text = path.read_text("utf-8-sig")
    except (OSError, UnicodeDecodeError):
        raise OpsError("Não foi possível ler os códigos. O arquivo precisa existir e ser texto em UTF-8.") from None
    codes = list(dict.fromkeys(line.strip() for line in text.splitlines() if line.strip()))
    if not 1 <= len(codes) <= MOST:
        raise OpsError(f"O arquivo precisa ter de 1 a {MOST} códigos de produto, um por linha.")
    return codes


def private(path: Path) -> Path:
    place = path.resolve()
    if any((one / ".git").exists() for one in place.parents):
        raise OpsError("O arquivo não pode ficar dentro de um repositório.")
    if not place.parent.is_dir() or place.exists() or trail_of(place).exists():
        raise OpsError("A pasta precisa existir, e o arquivo, não.")
    return place


async def read(
    company: uuid.UUID, unit: uuid.UUID, codes: Sequence[str], project: str
) -> tuple[list[dict[str, str]], Counter[str], Place]:
    access, bling = load_access_settings(), load_bling_settings()
    if Data.CATALOG not in bling.reads:  # antes de abrir o banco: sem a autorização, nada começa
        raise OpsError("Fechado: BLING_READS não tem “cadastro”. Só Lucas autoriza (docs/BLING_MODULES.md).")
    settings, accepted = require_database_settings(MigrationDatabase), accepted_scopes(bling.scope)
    Server(settings, project)
    database = Database(require_database_settings(WorkerDatabase))
    try:
        with connect(settings, autocommit=True) as admin:
            place = place_of(admin, company, unit, accepted)

            refused: list[OpsError] = []  # `bling_errors` trocaria a recusa por “tente de novo”

            async def same_place() -> None:
                try:
                    if await asyncio.to_thread(place_of, admin, company, unit, accepted) != place:
                        raise OpsError("A conexão mudou durante a leitura. Nada foi gravado.")
                except OpsError as exc:
                    refused.append(exc)
                    raise

            connection = service_connections(database, access, bling).of(Identity(SERVICE, company))
            reading = connection.reading(generation=place.generation)
            try:
                with bling_errors("A leitura do catálogo"), reading.only_while(same_place):
                    async with reading.kept_open():
                        try:
                            lot, counted = await take(reading, codes)
                        except OpsError as exc:
                            refused.append(exc)
                            raise
            except QueryFailed:
                if refused:
                    raise refused[0] from None
                raise
            await same_place()  # quem desligou durante a última consulta também impede o arquivo
            return lot, counted, place
    finally:
        await database.close()


def main(arguments: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_project_option(parser)
    parser.add_argument("--company", type=uuid.UUID, required=True, help="o ID da empresa no Teseu")
    parser.add_argument("--unit", type=uuid.UUID, required=True, help="o ID da unidade, com depósito vinculado")
    parser.add_argument("--codes", type=Path, required=True, help=f"arquivo com até {MOST} códigos, um por linha")
    parser.add_argument("--to", type=Path, required=True, help="onde gravar, fora de qualquer repositório")
    asked = parser.parse_args(arguments)
    install_sdk_log_redaction()  # o SDK pode registrar o corpo de uma resposta, com preço e fornecedor
    try:
        to, codes = private(asked.to), chosen(asked.codes)
        reading = read(asked.company, asked.unit, codes, asked.project)
        lot, counted, place = asyncio.run(reading, loop_factory=asyncio.SelectorEventLoop)
        now = datetime.now(UTC)
        written = document(lot, place, now)
        # A trilha vem antes: um lote sem trilha não pode existir, e uma trilha sem lote só diz que ele não saiu.
        save(trail_of(to), trail(written, len(codes), len(lot), counted, place, now))
        try:
            save(to, written)
        except OpsError:
            trail_of(to).unlink(missing_ok=True)  # a trilha é deste comando: `save` não a teria posto sobre outra
            raise
    except (OpsError, QueryFailed, AccessDenied, DatabaseError) as exc:
        sys.exit(str(exc))
    except (AccessConfigurationError, BlingConfigurationError, DatabaseConfigurationError) as exc:
        sys.exit(str(exc))
    except psycopg.Error as exc:
        sys.exit(f"O PostgreSQL recusou a operação (código {exc.sqlstate or '-'}). Nada foi gravado.")
    print(f"{len(lot)} produtos gravados. " + "; ".join(f"{why}: {count}" for why, count in counted.items()))


if __name__ == "__main__":
    main()
