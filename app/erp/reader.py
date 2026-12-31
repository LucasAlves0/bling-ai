"""Lê uma operação da lista de `coverage.py`, por MCP ou por REST, e devolve só os campos que a pessoa pode ver.

Nada daqui é escolhido pelo modelo: quem monta os argumentos é a aplicação, e eles são conferidos com o contrato público
antes de sair. A resposta também é conferida: um filtro que o Bling ignorou não pode passar por resposta certa.
"""

import math
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from typing import Any

from app.access.permissions import Permission
from app.bling_mcp import BlingReading
from app.erp.coverage import DATED, Operation, operations
from app.sales_service import Failure, QueryFailed
from app.tool_response import ResourceNotFound, UnexpectedToolResponse, read_document, read_has_more

PER_PAGE = 100
MOST_PAGES = 20
MOST_DAYS = 366  # o Bling recusa um período maior
MOST_IDS = 100
LONGEST = 500
NOT_ON = (
    "Esta consulta está pronta, mas ainda não foi ligada: falta conferir, com autorização, como o Bling responde em "
    "uma conta real."
)
NO_REST = (
    "O Bling só oferece esta consulta pela API REST, que pede um aplicativo e uma autorização que a empresa ainda não "
    "tem."
)
_INVISIBLE = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")
_LIMIT = 10**14


class NotAvailable(QueryFailed):
    """A consulta existe e não está ligada nesta instalação. Nada foi pedido ao Bling."""

    def __init__(self, shown: str) -> None:
        super().__init__(Failure.INVALID, shown)


type Row = dict[str, Any]
type Tree = dict[str, "Tree | None"]


@dataclass(frozen=True)
class Listed:
    """`gap` diz por que a lista não está inteira. Com ele, nenhuma soma dela vale como total."""

    rows: tuple[Row, ...]
    gap: str | None = None
    unproven: bool = False  # algum registro não traz a data que provaria o período pedido


class ErpReader:
    def __init__(self, may: Collection[Permission]) -> None:
        """`may` são as permissões que a pessoa tem na empresa toda: um custo sem VIEW_COSTS nem sai da resposta."""
        self._may = frozenset(may)

    async def one(self, bling: BlingReading, path: str, **given: Any) -> Row:
        operation = _known(path)
        arguments = checked(operation, given)
        document = await _ask(bling, operation, arguments)
        found = _data(document) if operation.wrapped else document
        if not found:
            raise ResourceNotFound()
        if isinstance(found, list) or not isinstance(found, dict):
            raise UnexpectedToolResponse("um registro que não é um objeto")
        ids = [value for name, value in arguments.items() if operation.parameters[name].startswith("/")]
        if len(ids) == 1 and "id" in found and str(found["id"]) != str(ids[0]):
            raise UnexpectedToolResponse("um registro que não foi pedido")
        return self._cleaned(operation, found)

    async def every(self, bling: BlingReading, path: str, most: int = MOST_PAGES, **given: Any) -> Listed:
        """Todas as páginas, ou por que não."""
        operation = _known(path)
        sizes = {"limite": PER_PAGE} if "limite" in operation.parameters else {}
        rows: list[Row] = []
        seen: set[Any] = set()
        proven = True
        before: list[Any] = []
        for page in range(1, most + 1):
            paging = {"pagina": page, **sizes} if operation.paged else {}
            arguments = checked(operation, given | paging)
            document = await _ask(bling, operation, arguments)
            found = _rows(document)
            # Um registro que saiu de uma página já lida puxa os seguintes, e um deles não é visto em nenhuma. A página
            # anterior, lida de novo depois desta, mostra isso.
            if page > 1:
                again = _rows(await _ask(bling, operation, arguments | {"pagina": page - 1}))
                if [one.get("id") for one in again] != before:
                    return Listed(tuple(rows), CHANGED, not proven)
            before = [one.get("id") for one in found]
            for one in found:
                proven &= _honours(operation, arguments, one)
                identity = one.get("id")
                if identity is not None and identity in seen:  # a lista andou enquanto era lida
                    return Listed(tuple(rows), CHANGED, not proven)
                seen.add(identity)
                rows.append(self._cleaned(operation, one))
            # Sem o aviso do Bling, só uma página vazia prova que acabou: a página dele pode ser menor que a pedida.
            more = _has_more(document)
            if not operation.paged or more is False or not found:
                gap = "O Bling indicou que há mais, e a página veio vazia." if more else None
                return Listed(tuple(rows), gap, not proven)
        return Listed(tuple(rows), f"Há mais do que {most} páginas.", not proven)

    def _cleaned(self, operation: Operation, row: Mapping[str, Any]) -> Row:
        return _only(row, _tree(operation.path, self._may))


def _known(path: str) -> Operation:
    operation = operations().get(path)
    if operation is None or operation.left_out:
        raise ValueError("Operação não permitida.")
    return operation


async def _ask(bling: BlingReading, operation: Operation, arguments: dict[str, Any]) -> Any:
    if operation.tool is None:
        if not bling.has_rest:
            raise NotAvailable(NO_REST)
        return await bling.call_rest(operation.path, arguments)
    if operation.tool not in bling.tools:
        raise NotAvailable(NOT_ON)
    result = await bling.call_read_tool(operation.tool, arguments)
    document = read_document(result)
    more = read_has_more(result)
    return document if more is None else document | {"_meta": {"has_more": more}}


def _data(document: Any) -> Any:
    """Sem `data`, a resposta é outra coisa, como um erro escrito à mão. Tratá-la como vazia diria “nenhuma conta”."""
    if not isinstance(document, dict) or "data" not in document:
        raise UnexpectedToolResponse("uma resposta sem “data”")
    return document["data"]


def _rows(document: Any) -> list[dict[str, Any]]:
    found = _data(document)
    found = [] if found is None else found
    if not isinstance(found, list) or not all(isinstance(one, dict) for one in found):
        raise UnexpectedToolResponse("uma lista que não é de objetos")
    return found


def _has_more(document: Any) -> bool | None:
    meta = document.get("_meta") if isinstance(document, dict) else None
    more = meta.get("has_more") if isinstance(meta, dict) else None
    return more if isinstance(more, bool) else None


# --- o que sai daqui ---------------------------------------------------------------------------


def checked(operation: Operation, given: Mapping[str, Any]) -> dict[str, Any]:
    """Os argumentos no formato do contrato. Um nome que ele não tem é um defeito nosso, e nunca sai."""
    if unknown := given.keys() - operation.parameters.keys():
        raise ValueError(f"Parâmetro que {operation.path} não tem: {', '.join(sorted(unknown))}.")
    sent = {name: _argument(name, operation.parameters[name], value) for name, value in given.items()}
    if missing := {name for name, kind in operation.parameters.items() if kind.endswith("!")} - sent.keys():
        raise ValueError(f"Faltou em {operation.path}: {', '.join(sorted(missing))}.")
    for first in sent:
        last = re.sub(r"Inici(?:al|o)$", "Final", first)
        if last != first and last in sent:
            start, end = date.fromisoformat(sent[first]), date.fromisoformat(sent[last])
            if start > end:
                raise QueryFailed(Failure.INVALID, "A data inicial não pode ser posterior à final.")
            if (end - start).days >= MOST_DAYS:
                raise QueryFailed(Failure.INVALID, "O Bling só consulta até um ano por vez. Escolha um período menor.")
    return sent


def _argument(name: str, kind: str, value: Any) -> Any:
    if "[]" in kind:
        if not isinstance(value, list | tuple) or not 1 <= len(value) <= MOST_IDS:
            raise ValueError(f"{name} precisa de 1 a {MOST_IDS} valores.")
        return [_argument(name, kind.replace("[]", ""), one) for one in value]
    if isinstance(value, date):
        return value.isoformat()
    if "integer" in kind:
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 2**63:
            raise ValueError(f"{name} não é um número inteiro.")
        return value
    if "boolean" in kind:
        if not isinstance(value, bool):
            raise ValueError(f"{name} não é sim ou não.")
        return value
    text = str(value)
    if name.startswith("data"):
        return date.fromisoformat(text).isoformat()
    if not text.strip() or len(text) > 100 or _INVISIBLE.search(text):
        raise ValueError(f"{name} não é um texto que se possa procurar.")
    return text


# --- o que volta -------------------------------------------------------------------------------

CHANGED = "A lista mudou enquanto era lida."
_STATUS = {"situacao": "situacao", "situacoes": "situacao", "idsSituacoes": "situacao.id"}


def _honours(operation: Operation, arguments: Mapping[str, Any], row: Mapping[str, Any]) -> bool:
    """O registro obedece ao filtro pedido, ou nada da lista serve: esconder os outros não a consertaria.

    Responde se ele traz as datas que provam o período. A situação que o contrato promete precisa vir: é por ela que as
    contas separam o que entrou do que falta.
    """
    periods = DATED.get(operation.path, {})
    if operation.path == "/contas/receber":  # o mesmo par de datas vale para o campo que `tipoFiltroData` diz
        periods = {"data": {"E": "dataEmissao", "V": "vencimento"}.get(arguments.get("tipoFiltroData", "E"), "")}
    proven = True
    for stem in {re.sub(r"(?:Inici(?:al|o)|Final)$", "", one) for one in arguments if one.startswith("data")}:
        day = str(row.get(periods.get(stem, "")) or "")[:10]
        if not re.fullmatch(r"[1-9]\d{3}-\d\d-\d\d", day):
            proven = False
            continue
        if not arguments.get(f"{stem}Inicial", day) <= day <= arguments.get(f"{stem}Final", day):
            raise UnexpectedToolResponse("um registro fora do período pedido")
    kind = row.get("tipo")  # entrada ou saída: o contrato não diz se vem como número ou texto
    if (
        operation.path == "/nfe"
        and "tipo" in arguments
        and isinstance(kind, int | str)
        and str(kind) != str(arguments["tipo"])
    ):
        raise UnexpectedToolResponse("um registro de outro tipo")
    for name, place in _STATUS.items():
        if name not in arguments:
            continue
        found: Any = row
        for step in place.split("."):
            found = found.get(step) if isinstance(found, Mapping) else None
        wanted = arguments[name] if isinstance(arguments[name], list) else [arguments[name]]
        if found is None and f"data[].{place}" not in operation.fields:
            continue
        if type(found) is not type(wanted[0]) or found not in wanted:
            raise UnexpectedToolResponse("um registro em outra situação, ou sem ela")
    return proven


@lru_cache(maxsize=512)
def _tree(path: str, may: frozenset[Permission]) -> Tree:
    whole: Tree = {}
    for name in operations()[path].readable(may):
        steps = re.sub(r"^data(?:\[\])?\.", "", name).replace("[]", "").split(".")
        at = whole
        for step in steps[:-1]:
            if at.get(step) is None:
                at[step] = {}
            at = at[step]
        at.setdefault(steps[-1], None)
    return whole


def _only(value: Any, tree: Tree | None) -> Any:
    if isinstance(value, list):
        return [_only(one, tree) for one in value]
    if tree is None:
        return _plain(value)
    if not isinstance(value, Mapping):
        return None
    return {name: _only(value[name], inner) for name, inner in tree.items() if name in value}


def _plain(value: Any) -> Any:
    """Um texto curto, sem caracteres invisíveis, ou um número que se possa somar. O resto vira “não informado”."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int | float):
        return value if math.isfinite(value) and abs(value) < _LIMIT else None
    if isinstance(value, str):
        text = _INVISIBLE.sub("", value).strip()
        return None if text in ("", "0000-00-00") else text[:LONGEST]
    return None
