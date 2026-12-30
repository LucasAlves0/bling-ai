"""Um lote pequeno do catálogo do Bling para a base de conhecimento: python -m ops.catalog_lot --help

Lê, pela conexão que a empresa já tem, só os produtos escolhidos, e grava o arquivo que a base importa. Só consulta.
Preço, custo, estoque e fornecedor podem vir na resposta do Bling: são descartados na memória e nunca gravados.
Fica fechado até `BLING_READS` ter `cadastro`, o que só Lucas autoriza (DT-49, docs/BLING_MODULES.md).
"""

import argparse
import asyncio
import json
import sys
import uuid
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.access.context import SERVICE, Identity
from app.access.permissions import Permission
from app.bling_mcp import BlingReading
from app.config import WorkerDatabase, load_access_settings, load_bling_settings, require_database_settings
from app.database.engine import Database
from app.erp.coverage import Data
from app.erp.reader import ErpReader
from app.pos.worker import service_connections
from app.sales_service import QueryFailed
from ops.server import OpsError

MOST = 30
SCHEMA = "teseu-kb/bling-catalog@2"
EVERY_STATE = 5  # sem isto, o Bling lista só os "últimos incluídos"
_STATES = {"A": "ativo", "I": "inativo"}
_TOOLS = frozenset({"listProducts", "getProduct", "listProductCategories"})


async def take(bling: BlingReading, codes: Sequence[str]) -> tuple[list[dict[str, str]], Counter[str]]:
    """Os produtos no formato da base, e quantos ficaram de fora ou incompletos, por motivo."""
    if missing := _TOOLS - bling.tools:
        raise OpsError(f"O tipo de dado “cadastro” não está ligado: falta {', '.join(sorted(missing))}.")
    reader = ErpReader({Permission.VIEW_STOCK})
    counted: Counter[str] = Counter()
    found = await reader.every(bling, "/produtos", most=2, criterio=EVERY_STATE, codigos=list(codes))
    if found.gap or {one.get("codigo") for one in found.rows} - set(codes):
        raise OpsError("O Bling não devolveu só os produtos pedidos. Nada foi gravado.")
    counted["não encontrado"] = len(set(codes) - {one["codigo"] for one in found.rows})
    named = await reader.every(bling, "/categorias/produtos")
    if named.gap:
        raise OpsError("A lista de categorias não veio inteira. Nada foi gravado.")
    names = {one["id"]: one.get("descricao") for one in named.rows}
    lot = []
    for one in found.rows:
        whole = await reader.one(bling, "/produtos/{idProduto}", idProduto=one["id"])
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


def document(lot: Sequence[dict[str, str]], company: str, unit: str, at: datetime) -> str:
    whole = {"schema": SCHEMA, "company": company, "unit": unit, "exported_at": at.isoformat(), "products": list(lot)}
    return json.dumps(whole, ensure_ascii=False, indent=2) + "\n"


def chosen(path: Path) -> list[str]:
    codes = list(dict.fromkeys(line.strip() for line in path.read_text("utf-8-sig").splitlines() if line.strip()))
    if not 1 <= len(codes) <= MOST:
        raise OpsError(f"O arquivo precisa ter de 1 a {MOST} códigos de produto, um por linha.")
    return codes


def private(path: Path) -> Path:
    place = path.resolve()
    if any((one / ".git").exists() for one in place.parents):
        raise OpsError("O arquivo não pode ficar dentro de um repositório.")
    if not place.parent.is_dir() or place.exists():
        raise OpsError("A pasta precisa existir, e o arquivo, não.")
    return place


async def read(company: uuid.UUID, codes: Sequence[str]) -> tuple[list[dict[str, str]], Counter[str]]:
    access, bling = load_access_settings(), load_bling_settings()
    if Data.CATALOG not in bling.reads:  # antes de abrir o banco: sem a autorização, nada começa
        raise OpsError("Fechado: BLING_READS não tem “cadastro”. Só Lucas autoriza (docs/BLING_MODULES.md).")
    database = Database(require_database_settings(WorkerDatabase))
    try:
        connection = service_connections(database, access, bling).of(Identity(SERVICE, company))
        reading = connection.reading(generation=await connection.generation())
        async with reading.kept_open():
            return await take(reading, codes)
    finally:
        await database.close()


def main(arguments: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--company", type=uuid.UUID, required=True, help="o ID da empresa no Teseu")
    parser.add_argument("--codes", type=Path, required=True, help=f"arquivo com até {MOST} códigos, um por linha")
    parser.add_argument("--labels", nargs=2, required=True, metavar=("EMPRESA", "UNIDADE"), help="apelidos para a base")
    parser.add_argument("--to", type=Path, required=True, help="onde gravar, fora de qualquer repositório")
    asked = parser.parse_args(arguments)
    try:
        place, codes = private(asked.to), chosen(asked.codes)
        lot, counted = asyncio.run(read(asked.company, codes), loop_factory=asyncio.SelectorEventLoop)
    except (OpsError, QueryFailed) as exc:
        sys.exit(str(exc))
    place.write_text(document(lot, *asked.labels, datetime.now(UTC)), encoding="utf-8")
    print(f"{len(lot)} produtos gravados. " + "; ".join(f"{why}: {count}" for why, count in counted.items()))


if __name__ == "__main__":
    main()
