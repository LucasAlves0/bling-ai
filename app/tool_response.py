"""Leitura das respostas das ferramentas do MCP do Bling.

As exceções daqui nunca carregam textos do provedor, que podem conter dados de clientes.
"""

import json
from decimal import Decimal, InvalidOperation
from typing import Any

from mcp_types import CallToolResult, TextContent


class ToolCallFailed(Exception):
    """A ferramenta respondeu com is_error."""


class ResourceNotFound(ToolCallFailed):
    """A ferramenta informou que o registro não existe."""


class UnexpectedToolResponse(Exception):
    """A resposta não tem o formato esperado. `shape` descreve só a estrutura, sem valores."""

    def __init__(self, shape: str) -> None:
        self.shape = shape
        super().__init__(shape)


def _documents(result: CallToolResult) -> list[Any]:
    """Conteúdo JSON da resposta: estruturado, se houver, ou o início dos blocos de texto.

    O Bling devolve o JSON seguido de uma nota em texto ("---" e um aviso sobre os
    campos), por isso só o primeiro documento de cada bloco é lido.
    """
    if result.structured_content is not None:
        return [result.structured_content]
    documents = []
    for block in result.content:
        if isinstance(block, TextContent):
            try:
                document, _ = json.JSONDecoder().raw_decode(block.text.lstrip())
            except ValueError:
                continue
            documents.append(document)
    return documents


def describe_shape(result: CallToolResult) -> str:
    blocks = ",".join(block.type for block in result.content) or "nenhum"
    kinds = ",".join(type(document).__name__ for document in _documents(result)) or "nenhum"
    return f"blocos={blocks}; json={kinds}"


def is_not_found(result: CallToolResult) -> bool:
    text = " ".join(block.text for block in result.content if isinstance(block, TextContent))
    return bool(result.is_error) and "RESOURCE_NOT_FOUND" in text


def _raise_tool_error(result: CallToolResult) -> None:
    if is_not_found(result):
        raise ResourceNotFound()
    raise ToolCallFailed()


def read_document(result: CallToolResult) -> dict[str, Any]:
    """O objeto inteiro da resposta, para as que não usam `data`."""
    if result.is_error:
        _raise_tool_error(result)
    for document in _documents(result):
        if isinstance(document, dict):
            return document
    raise UnexpectedToolResponse(describe_shape(result))


def read_data(result: CallToolResult) -> Any:
    """Conteúdo de `data` na resposta."""
    if result.is_error:
        _raise_tool_error(result)
    for document in _documents(result):
        if isinstance(document, dict) and "data" in document:
            return document["data"]
    raise UnexpectedToolResponse(describe_shape(result))


def read_list(result: CallToolResult) -> list[dict[str, Any]]:
    """`data` como lista de objetos; null equivale a lista vazia."""
    data = read_data(result)
    if data is None:
        return []
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise UnexpectedToolResponse(describe_shape(result))
    return data


MOST = Decimal(10) ** 12  # um preço ou saldo acima disto é defeito da resposta


def read_amount(value: Any, name: str) -> Decimal | None:
    """Um valor da resposta, exato. None é "não informou". O expoente é conferido antes de qualquer conta com ele: o
    menor `float` cabe, e “1E-999999” não."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise UnexpectedToolResponse(f"{name} não é número")
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise UnexpectedToolResponse(f"{name} não é número") from None
    exponent = amount.as_tuple().exponent
    if not isinstance(exponent, int) or not -400 <= exponent <= 12 or abs(amount) > MOST:
        raise UnexpectedToolResponse(f"{name} não é número")
    return amount


def read_has_more(result: CallToolResult) -> bool | None:
    # O contrato cita "has_more no campo _meta" sem dizer se é o _meta do resultado MCP
    # ou o do JSON devolvido; os dois são aceitos.
    candidates = [result.meta, *(d.get("_meta") for d in _documents(result) if isinstance(d, dict))]
    for meta in candidates:
        if isinstance(meta, dict) and isinstance(meta.get("has_more"), bool):
            return meta["has_more"]
    return None
