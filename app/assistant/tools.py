"""O que o modelo pode propor e o que a aplicação faz com a proposta. A lista é fechada, e tudo aqui é leitura.

O modelo escolhe uma consulta e os argumentos. Daqui para a frente ele não participa: quem confere, consulta, soma e
escreve a resposta é a aplicação, e nenhum registro do Bling volta para o modelo.
"""

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from functools import partial
from typing import Annotated, Any, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from app.access.capabilities import refusal
from app.access.context import Identity
from app.access.links import deposit_scope
from app.access.permissions import Access, Permission, Reach
from app.assistant.contracts import ToolSpec
from app.assistant.conversations import Kind, Whole
from app.assistant.phrases import brl, describe_page, describe_total, period, year_was_informed
from app.business_rules.policy import Relative
from app.database.engine import Database
from app.products.service import NO_SOURCE, ProductsResponse, StockState, find_products
from app.products.source import ProductSource, SearchBy
from app.sales_service import (
    MAX_LIMIT,
    Company,
    Failure,
    IsoDate,
    QueryFailed,
    SalesOrdersResponse,
    SalesTotalResponse,
    StatusGroup,
    orders_of,
    periods_of,
    total_of,
)

ORDERS = "consultar_pedidos_de_venda"
TOTAL = "calcular_total_de_vendas"
PRODUCT = "procurar_produto"
MISSING = "pedir_informacao"
SHOWN_ORDERS = 20
SHOWN_PRODUCTS = 10


class Use(Company, Protocol):
    """`CompanyUse`, em app/routers/guard.py, com o que as consultas de produto também precisam."""

    database: Database

    async def access(self) -> Access: ...


@dataclass(frozen=True)
class Lookup:
    """Uma consulta que esta conversa já fez, como foi conferida e feita. Só critérios, sem nenhum resultado."""

    tool: str
    start: date | None = None
    end: date | None = None
    group: StatusGroup | None = None
    by: SearchBy | None = None
    text: str | None = None
    unit: UUID | None = None

    def stored(self) -> dict[str, Any]:
        found = {
            "ferramenta": self.tool,
            "data_inicial": self.start and self.start.isoformat(),
            "data_final": self.end and self.end.isoformat(),
            "grupo": self.group,
            "por": self.by,
            "texto": self.text,
            "unidade": self.unit and str(self.unit),
        }
        return {key: value for key, value in found.items() if value is not None}


@dataclass(frozen=True)
class Outcome:
    whole: Whole
    table: dict[str, Any] | None = None  # para a tela, e não para guardar


@dataclass(frozen=True)
class Asked:
    """De onde a proposta veio, e quem pergunta."""

    use: Use
    who: Identity
    message: str
    products: ProductSource | None
    now: datetime


# --- respostas prontas -----------------------------------------------------------------------

_ASK = {
    "periodo": "Qual período devo consultar? Informe a data inicial e a final com o ano, por exemplo: "
    "“entre 1 e 7 de dezembro de 2026”.",
    "produto": "Qual produto? Informe o código ou ao menos três letras da descrição.",
    "unidade": "De qual unidade? Informe o nome dela.",
    "situacao": "Quais situações? Posso separar as que contam no total, as em aberto e as canceladas.",
}


def clarify(text: str) -> Outcome:
    return Outcome(Whole(Kind.CLARIFY, text))


def refuse(text: str) -> Outcome:
    return Outcome(Whole(Kind.REFUSED, text))


# --- o que o modelo pode propor ----------------------------------------------------------------


class _Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Period(_Arguments):
    data_inicial: IsoDate | None
    data_final: IsoDate | None
    periodo: Annotated[Relative | None, Field(strict=False)]


class _Orders(_Period):
    grupo: Annotated[StatusGroup | None, Field(strict=False)]
    pagina: Annotated[int, Field(ge=1, le=10_000)] | None
    limite: Annotated[int, Field(ge=1, le=MAX_LIMIT)] | None


class _Total(_Period):
    pass


class _Product(_Arguments):
    codigo: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)] | None
    descricao: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)] | None


class _Missing(_Arguments):
    falta: Literal["periodo", "produto", "unidade", "situacao"]


def _schema(**properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _text(description: str) -> dict[str, Any]:
    return {"type": ["string", "null"], "description": description}


def _choice(values: list[str], description: str) -> dict[str, Any]:
    return {"type": ["string", "null"], "enum": [*values, None], "description": description}


_DATES = {
    "data_inicial": _text("Primeiro dia, em YYYY-MM-DD. null se a mensagem não informar dia, mês e ano."),
    "data_final": _text("Último dia, incluído, em YYYY-MM-DD. null se a mensagem não informar dia, mês e ano."),
    "periodo": _choice(
        [one.value for one in Relative],
        "Só se a pessoa disser hoje, esta semana ou este mês. As datas ficam null: quem as calcula é a aplicação.",
    ),
}
_NO_GUESS = "Nunca suponha datas nem o ano. "


@dataclass(frozen=True)
class Tool:
    spec: ToolSpec
    arguments: type[_Arguments]
    needs: Permission
    run: Callable[[Asked, Any], Awaitable[Outcome]]


# --- vendas --------------------------------------------------------------------------------


async def _dates(asked: Asked, found: _Period) -> tuple[date, date] | Outcome:
    """As datas que a pessoa disse, ou as que a empresa definiu para um nome. Nenhuma suposta."""
    if found.periodo is not None:
        if found.data_inicial or found.data_final:
            return clarify(_ASK["periodo"])
        named = await periods_of(asked.use, asked.now)
        for one in named.periodos:
            if one.nome is found.periodo:
                return one.data_inicial, one.data_final
        return clarify("A empresa ainda não definiu o que são hoje, esta semana e este mês. " + _ASK["periodo"])
    if found.data_inicial is None or found.data_final is None:
        return clarify(_ASK["periodo"])
    if not all(year_was_informed(day, asked.message) for day in (found.data_inicial, found.data_final)):
        return clarify(_ASK["periodo"])
    if found.data_inicial > found.data_final:
        return clarify(
            f"A data inicial ({found.data_inicial:%d/%m/%Y}) é posterior à final ({found.data_final:%d/%m/%Y}). "
            "Qual é o período certo?"
        )
    return found.data_inicial, found.data_final


_GROUPS = {
    StatusGroup.COUNTED: "As que contam no total",
    StatusGroup.OPEN: "Pedidos em aberto",
    StatusGroup.CANCELLED: "Vendas canceladas",
}


def _detail(source: str, at: datetime, criteria: list[tuple[str, str]], lookup: Lookup, **more: Any) -> dict[str, Any]:
    return {
        "fonte": source,
        "em": at.isoformat(),
        "criterios": [list(one) for one in criteria],
        "consulta": lookup.stored(),
        **{key: value for key, value in more.items() if value},
    }


def _orders_table(page: SalesOrdersResponse) -> dict[str, Any] | None:
    if not page.pedidos:
        return None
    rows = []
    for order in page.pedidos[:SHOWN_ORDERS]:
        day, amount = order.get("data"), order.get("total")
        number = isinstance(amount, int | float) and not isinstance(amount, bool)
        shown_day = f"{date.fromisoformat(day):%d/%m/%Y}" if re.fullmatch(r"[1-9]\d{3}-\d\d-\d\d", str(day)) else None
        rows.append([str(order.get("numero") or "") or None, shown_day, brl(amount) if number else None])
    more = len(page.pedidos) - len(rows)
    return {
        "titulo": f"Pedidos {period(page.data_inicial, page.data_final)}",
        "colunas": ["Pedido", "Data", "Total"],
        "linhas": rows,
        "nota": f"Mais {more} nesta página. Veja todos em Vendas." if more > 0 else None,
    }


async def _orders(asked: Asked, found: _Orders) -> Outcome:
    dates = await _dates(asked, found)
    if isinstance(dates, Outcome):
        return dates
    page = await orders_of(asked.use, *dates, found.pagina or 1, found.limite or SHOWN_ORDERS, grupo=found.grupo)
    criteria = [("Período", period(*dates)), ("Data", "Data do pedido"), ("Lojas", "Todas as lojas somadas")]
    if found.grupo:
        criteria.append(("Situações", _GROUPS[found.grupo]))
    lookup = Lookup(ORDERS, *dates, group=found.grupo)
    detail = _detail("Bling", asked.now, criteria, lookup, avisos=[page.aviso] if page.aviso else [])
    text = describe_page(page)
    if found.grupo:
        text = f"{_GROUPS[found.grupo]}: {text[0].lower()}{text[1:]}"
    return Outcome(Whole(Kind.LOOKUP, text, detail, Permission.VIEW_ORDERS), _orders_table(page))


async def _total(asked: Asked, found: _Total) -> Outcome:
    dates = await _dates(asked, found)
    if isinstance(dates, Outcome):
        return dates
    total: SalesTotalResponse = await total_of(asked.use, *dates)
    criteria = [
        ("Período", period(*dates)),
        ("Situações somadas", ", ".join(total.criterios.situacoes)),
        ("Data", total.criterios.data),
        ("Valor", total.criterios.valor),
        ("Lojas", total.criterios.lojas),
        ("Regra da empresa", f"versão {total.regra.versao}" if total.regra.versao else "regra inicial do Teseu"),
        ("Pedidos lidos", str(total.pedidos_consultados)),
    ]
    warnings = [] if total.completo else ["Cálculo incompleto: não use como total do período."]
    if total.regra.substituida:
        warnings.append("A empresa publicou outra regra durante este cálculo. Refaça a pergunta para usá-la.")
    if total.situacoes_desconhecidas:
        warnings.append(
            f"{total.situacoes_desconhecidas} pedidos têm uma situação que a conta não lista e ficaram fora."
        )
    detail = _detail("Bling", total.calculado_em, criteria, Lookup(TOTAL, *dates), avisos=warnings)
    return Outcome(Whole(Kind.LOOKUP, describe_total(total), detail, Permission.VIEW_REVENUE))


# --- produtos e estoque ----------------------------------------------------------------------

_STATES = {
    StockState.UNKNOWN: "Não informado pelo Bling",
    StockState.PARTIAL: "Incompleto: falta o saldo de algum depósito",
    StockState.NO_DEPOSIT: "Nenhum depósito ligado",
    StockState.FAILED: "Não foi possível consultar",
}


def quantity(stock: Any) -> str:
    return (
        f"{stock.disponivel.normalize():f}".replace(".", ",") if stock.disponivel is not None else _STATES[stock.estado]
    )


def _describe_products(found: ProductsResponse, text: str) -> str:
    if not found.produtos:
        return f"Não encontrei nenhum produto para “{text}”."
    if len(found.produtos) > 1 or found.tem_mais:
        return f"Encontrei mais de um produto para “{text}”. Confira o código antes de vender."
    (one,) = found.produtos
    name = f"{one.descricao} (código {one.codigo})" if one.codigo else one.descricao
    if one.estoque.disponivel is None:
        return f"{name}. Estoque: {_STATES[one.estoque.estado][0].lower()}{_STATES[one.estoque.estado][1:]}."
    return f"{name}: {quantity(one.estoque)} disponível no estoque consultado."


def _named_in(value: str, message: str) -> bool:
    """O código precisa ter sido escrito pela pessoa, com os mesmos zeros e hifens. O modelo não o corrige."""
    return re.search(rf"(?<![\w-]){re.escape(value)}(?![\w-])", message, re.IGNORECASE) is not None


async def _product(asked: Asked, found: _Product) -> Outcome:
    if asked.products is None:
        return refuse(NO_SOURCE)
    if (found.codigo is None) == (found.descricao is None):
        return clarify(_ASK["produto"])
    by, text = (SearchBy.CODE, found.codigo) if found.codigo else (SearchBy.DESCRIPTION, found.descricao)
    if by is SearchBy.CODE and not _named_in(text, asked.message):
        return clarify(_ASK["produto"])
    if by is SearchBy.DESCRIPTION and len(text) < 3:
        return clarify(_ASK["produto"])
    source = asked.products
    scope = partial(deposit_scope, asked.use.database, asked.who, Permission.VIEW_STOCK)
    result: ProductsResponse = await asked.use.run(
        Permission.VIEW_STOCK, lambda bling: find_products(bling, source, scope, by, text, 1, SHOWN_PRODUCTS)
    )
    access = await asked.use.access()
    units = None if access.reach(Permission.VIEW_STOCK) is Reach.COMPANY else access.units
    criteria = [("Código" if by is SearchBy.CODE else "Descrição", text), ("Depósitos", result.escopo)]
    warnings = [*result.avisos, *(["Os saldos têm mais de 15 minutos."] if result.defasado else [])]
    detail = _detail(
        result.fonte,
        result.estoque_em or asked.now,
        criteria,
        Lookup(PRODUCT, by=by, text=text),
        avisos=warnings,
        simulada=result.simulada,
    )
    table = {
        "titulo": f"Produtos para “{text}”",
        "colunas": ["Código", "Descrição", "Disponível"],
        "linhas": [[one.codigo, one.descricao, quantity(one.estoque)] for one in result.produtos],
        "nota": "Há mais produtos. Veja em Produtos." if result.tem_mais else None,
    }
    whole = Whole(Kind.LOOKUP, _describe_products(result, text), detail, Permission.VIEW_STOCK, units)
    return Outcome(whole, table if result.produtos else None)


async def _missing(_: Asked, found: _Missing) -> Outcome:
    return clarify(_ASK[found.falta])


REGISTRY: Mapping[str, Tool] = {
    tool.spec.name: tool
    for tool in (
        Tool(
            ToolSpec(
                ORDERS,
                "Lista os pedidos de venda da empresa toda em um período. Só consulta: não cria nem altera nada, não "
                "calcula totais e não filtra por cliente, vendedor ou loja. " + _NO_GUESS,
                _schema(
                    **_DATES,
                    grupo=_choice(
                        [one.value for one in StatusGroup],
                        "incluidas: contam como venda. abertas: ainda em aberto. canceladas: desfeitas. null: todas.",
                    ),
                    pagina={"type": ["integer", "null"], "description": "Página pedida, a partir de 1, ou null."},
                    limite={
                        "type": ["integer", "null"],
                        "description": f"Pedidos por página, até {MAX_LIMIT}, ou null.",
                    },
                ),
            ),
            _Orders,
            Permission.VIEW_ORDERS,
            _orders,
        ),
        Tool(
            ToolSpec(
                TOTAL,
                "Calcula a quantidade e o valor das vendas da empresa toda em um período, pela regra da empresa. Não "
                "use para uma situação, uma loja, um cliente ou um produto, nem para valor faturado ou recebido. "
                + _NO_GUESS,
                _schema(**_DATES),
            ),
            _Total,
            Permission.VIEW_REVENUE,
            _total,
        ),
        Tool(
            ToolSpec(
                PRODUCT,
                "Procura um produto da loja pelo código exato ou por parte da descrição e informa o estoque que a "
                "pessoa pode ver. Não diz em qual aparelho a peça serve.",
                _schema(
                    codigo=_text("O código como a pessoa escreveu, com zeros e hifens, ou null."),
                    descricao=_text("Parte da descrição, se não houver código, ou null."),
                ),
            ),
            _Product,
            Permission.VIEW_STOCK,
            _product,
        ),
        Tool(
            ToolSpec(
                MISSING,
                "Pergunta à pessoa o que falta para consultar os dados da loja. Use em vez de supor.",
                _schema(falta={"type": "string", "enum": list(_ASK), "description": "O que falta."}),
            ),
            _Missing,
            Permission.USE_CHAT,
            _missing,
        ),
    )
}


def offered(access: Access, products: ProductSource | None) -> tuple[ToolSpec, ...]:
    """Só o que o perfil permite e a instalação sabe fazer. O modelo não fica sabendo do resto."""
    return tuple(
        tool.spec
        for name, tool in REGISTRY.items()
        if refusal(access, tool.needs) is None and not (name == PRODUCT and products is None)
    )


async def run(name: str, arguments: dict[str, Any], asked: Asked) -> Outcome:
    """Confere a proposta e consulta. O nome já foi conferido com o que foi oferecido."""
    tool = REGISTRY[name]
    if reason := refusal(await asked.use.access(), tool.needs):  # o perfil pode ter mudado enquanto o modelo escrevia
        return refuse(reason)
    try:
        found = tool.arguments.model_validate(arguments)
    except ValidationError as exc:
        fields = {error["loc"][0] for error in exc.errors() if error["loc"]}
        if fields & {"data_inicial", "data_final", "periodo"}:
            return clarify("Não entendi o período. " + _ASK["periodo"])
        if fields & {"pagina", "limite"}:
            return clarify(f"Posso trazer de 1 a {MAX_LIMIT} pedidos por página, a partir da página 1.")
        return clarify("Não entendi o que consultar. Reescreva a pergunta com o período, o produto ou a situação.")
    try:
        return await tool.run(asked, found)
    except QueryFailed as exc:
        if exc.kind in (Failure.INVALID, Failure.RECONNECT):
            return refuse(exc.shown)
        raise
