"""O que a aplicação usa de cada ferramenta do Bling, e se o catálogo publicado ainda permite.

O Bling pode mudar uma ferramenta sem avisar. A conferência é feita na mesma sessão da consulta, antes de executar:
só a ferramenta que mudou para, e as outras continuam.
"""

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from mcp_types import Tool
from referencing import Registry
from referencing.exceptions import Unresolvable

# Um exemplo do que é enviado a cada ferramenta. Um teste compara as chaves com as consultas de verdade.
USES: dict[str, dict[str, Any]] = {
    "listSalesOrders": {
        "dataInicial": "2026-01-01",
        "dataFinal": "2026-01-31",
        "pagina": 1,
        "limite": 100,
        "fields": ["id", "numero", "numeroLoja", "data", "total", "situacao", "loja"],
    },
    "getSalesOrder": {"idPedidoVenda": 1},
    "listStatusModules": {},
    "listStatusModuleTransitions": {"idModuloSistema": 1},
}
# O que para de funcionar com cada uma, para quem lê a página.
CAPABILITIES = {
    "listSalesOrders": "Lista de pedidos e total de vendas",
    "getSalesOrder": "Detalhe de um pedido",
    "listStatusModules": "Nomes das situações e total de vendas",
    "listStatusModuleTransitions": "Nomes das situações e total de vendas",
}


class ContractChanged(Exception):
    """A ferramenta não aceita mais o que a aplicação envia. Nada foi executado."""

    def __init__(self) -> None:
        super().__init__("O contrato de uma ferramenta do Bling mudou.")


@dataclass(frozen=True)
class Catalog:
    """O que se guarda do catálogo: nomes e um resumo, nunca os textos dele."""

    tools: tuple[str, ...]
    broken: frozenset[str]
    fingerprint: bytes
    # Só na memória e só durante a consulta: os contratos de onde o resto saiu.
    _used: dict[str, Tool] = field(default_factory=dict, repr=False, compare=False)

    def accepts(self, name: str, arguments: dict[str, Any]) -> bool:
        """Se o contrato desta sessão aceita exatamente o que será enviado, e não só o exemplo de `USES`."""
        return name not in self.broken and name in self._used and _accepts(self._used[name], arguments)


def read_catalog(tools: Iterable[Tool], more: Mapping[str, dict[str, Any]] | None = None) -> Catalog:
    """`more` são as leituras que esta instalação ligou além das de sempre, com o que é enviado a cada uma."""
    found, uses = {tool.name: tool for tool in tools}, USES | dict(more or {})
    used = {name: _contract(found[name]) for name in sorted(uses) if name in found}
    text = json.dumps(used, sort_keys=True, ensure_ascii=False, default=str)
    return Catalog(
        tuple(sorted(found)),
        frozenset(name for name, sample in uses.items() if name not in found or not _accepts(found[name], sample)),
        hashlib.sha256(text.encode()).digest(),
        {name: found[name] for name in used},
    )


def _contract(tool: Tool) -> dict[str, Any]:
    # Sem a descrição: uma frase melhor não muda o que a ferramenta aceita.
    return tool.model_dump(mode="json", include={"input_schema", "output_schema", "annotations"}, exclude_none=True)


def _accepts(tool: Tool, sample: dict[str, Any]) -> bool:
    if tool.annotations is not None and tool.annotations.read_only_hint is False:
        return False  # deixou de se declarar uma leitura
    schema = tool.input_schema
    declared = schema.get("properties")
    if not isinstance(declared, dict):
        declared = {}
    # Um parâmetro que sumiu pode ser só ignorado pelo Bling: sem o filtro de datas, viriam os pedidos de sempre.
    if not sample.keys() <= declared.keys():
        return False
    try:
        Draft202012Validator.check_schema(schema)
        # O registro vazio impede que uma referência do contrato faça o servidor buscar um endereço.
        return Draft202012Validator(schema, registry=Registry()).is_valid(sample)
    except (SchemaError, Unresolvable, RecursionError):
        return False
