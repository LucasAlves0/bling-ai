"""O cadastro de produtos da empresa no formato que a base lê: `teseu-kb/bling-catalog@1`.

Só a montagem do arquivo. Nenhuma fonte do Teseu entrega hoje marca, categoria, código do fabricante e GTIN, e a
leitura do Bling real ainda não foi autorizada: por isso não há rota nem tarefa que use isto. Preço, custo, estoque,
fornecedor e qualquer outro campo não têm onde entrar.
"""

import json
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

from app.assistant.phrases import fold
from app.knowledge.contract import normalize
from app.knowledge.contributions import PERSONAL, clean

SCHEMA = "teseu-kb/bling-catalog@1"


@dataclass(frozen=True)
class CatalogProduct:
    """Os códigos são texto: um número já teria perdido os zeros da frente."""

    id: str
    sku: str
    title: str
    active: bool
    brand: str | None = None
    category: str | None = None  # a comercial, da empresa: quem diz a que aparelho ela corresponde é a base
    manufacturer_code: str | None = None
    gtin: str | None = None
    ncm: str | None = None


@dataclass
class Report:
    sent: int = 0
    held: dict[str, int] = field(default_factory=dict)  # o motivo e quantos
    # O mesmo produto com dois SKUs, talvez. Nenhum é descartado: quem decide é uma pessoa.
    possible_duplicates: list[tuple[str, ...]] = field(default_factory=list)


def export(products: Iterable[CatalogProduct], exported_at: datetime) -> tuple[bytes, Report]:
    if exported_at.tzinfo is None:
        raise ValueError("A data precisa do fuso.")
    listed = list(products)
    repeated = {sku for sku, times in Counter(clean(one.sku) for one in listed).items() if times > 1}
    held: Counter[str] = Counter()
    groups: dict[tuple[str, ...], set[str]] = defaultdict(set)
    rows = []
    for one in sorted(listed, key=lambda one: (one.sku, one.id)):
        texts = {
            "bling_product_id": one.id, "sku": one.sku, "titulo_higienizado": one.title, "marca": one.brand,
            "categoria_comercial": one.category, "codigo_fabricante": one.manufacturer_code, "gtin": one.gtin,
            "ncm": one.ncm,
        }  # fmt: skip
        if any(value is not None and not isinstance(value, str) for value in texts.values()):
            raise ValueError("Todo campo é texto: um número perderia os zeros da frente.")
        row = {name: clean(value) for name, value in texts.items() if value and clean(value)}
        sku = row.get("sku")
        if not (sku and row.get("bling_product_id") and row.get("titulo_higienizado")):
            held["campo_obrigatorio_vazio"] += 1
            continue
        if sku in repeated:  # o mesmo SKU em dois produtos: não há como saber qual é o certo
            held["sku_repetido"] += 1
            continue
        if PERSONAL.search(row["titulo_higienizado"]):
            held["dado_pessoal"] += 1
            continue
        row["situacao"] = "ativo" if one.active else "inativo"
        rows.append(row)
        # O mesmo código de duas marcas são duas peças: sem a marca, não há o que comparar.
        if (brand := row.get("marca")) and (code := normalize(row.get("codigo_fabricante", ""))):
            groups["codigo", fold(brand), code].add(sku)
        if gtin := row.get("gtin"):
            groups["gtin", gtin].add(sku)
    report = Report(
        len(rows), dict(held), sorted({tuple(sorted(skus)) for skus in groups.values() if len(skus) > 1})
    )  # fmt: skip
    envelope = {"schema": SCHEMA, "exported_at": exported_at.isoformat(), "products": rows}
    return json.dumps(envelope, ensure_ascii=False, indent=1).encode("utf-8"), report
