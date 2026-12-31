"""O que o modelo pode propor e o que a aplicação faz com a proposta. A lista é fechada, e tudo aqui é leitura.

O modelo escolhe uma consulta e os argumentos. Daqui para a frente ele não participa: quem confere, consulta, soma e
escreve a resposta é a aplicação, e nenhum registro do Bling volta para o modelo.
"""

import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from functools import partial
from typing import Annotated, Any, Literal, Protocol, get_args

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from app.access.capabilities import NO_UNITS_YET, UNIT_NOT_SEPARATED, refusal
from app.access.context import Identity, company_transaction
from app.access.links import deposit_scope
from app.access.permissions import Access, AccessDenied, Permission
from app.assistant import analysis, erp, erp_answers, guidance, heard, library, meaning, planning, technical, web
from app.assistant.context import Before, Lookup, Place, pick, places, which
from app.assistant.contracts import ToolSpec
from app.assistant.conversations import Kind, Whole
from app.assistant.erp import ERP, Topic
from app.assistant.heard import Status, Time, When
from app.assistant.library import LIBRARY
from app.assistant.meaning import Meaning, Operation, Refers
from app.assistant.phrases import brl, describe_page, describe_total, fold, period
from app.assistant.planning import ANALYSIS, Ask, Waits
from app.assistant.proof import Proof, Witness
from app.assistant.speech import NOT_LOOKED, Subject, subject
from app.assistant.technical import TECHNICAL
from app.assistant.web import WEB
from app.bling_mcp import BlingReading
from app.business_rules.policy import Relative
from app.business_rules.versions import RulesVersion
from app.database.engine import Database
from app.erp.reader import NOT_ON, NotAvailable
from app.knowledge import answers
from app.knowledge import library as shelves
from app.knowledge.answers import About, State
from app.knowledge.contract import Channel
from app.knowledge.embeddings import Embedder
from app.knowledge.lookup import Published
from app.knowledge.published import current
from app.products.analysis import Metric
from app.products.service import NO_SOURCE, Found, ProductsResponse, StockState, find_products
from app.products.sold import SoldSource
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
from app.websearch.query import asks, asks_both
from app.websearch.service import WebSearch
from app.websearch.settings import Mode, NotNow, WebPolicy

logger = logging.getLogger("uvicorn.error")

ORDERS = "consultar_pedidos_de_venda"
TOTAL = "calcular_total_de_vendas"
PRODUCT = "procurar_produto"
MISSING = "pedir_informacao"
GUIDE = "orientar"
SHOWN_ORDERS = 20
SHOWN_PRODUCTS = 10
MOST_IN_STOCK = 5  # peças da base procuradas no estoque em uma pergunta: cada uma é uma leitura do Bling


class Use(Company, Protocol):
    """`CompanyUse`, em app/routers/guard.py, com o que as consultas de produto também precisam."""

    database: Database

    async def access(self) -> Access: ...

    async def rules(self) -> RulesVersion: ...


@dataclass(frozen=True)
class Outcome:
    whole: Whole
    table: dict[str, Any] | None = None  # para a tela, e não para guardar
    search: web.Search | None = None  # o que ainda falta procurar na internet: quem faz é `online`
    pages: dict[str, Any] | None = None  # os trechos das páginas, também só para a tela


@dataclass(frozen=True)
class Asked:
    """De onde a proposta veio, e quem pergunta."""

    use: Use
    who: Identity
    message: str
    products: ProductSource | None
    now: datetime
    before: Before = Before()
    codes: tuple[str, ...] = ()  # conferidos pela pessoa em um arquivo: valem como se ela os tivesse escrito
    confirmed: tuple[str, ...] = ()  # os outros valores conferidos por ela, para uma descrição
    still: Callable[[], Awaitable[None]] | None = None  # se o assistente e o modelo continuam aprovados
    reused: list[str] = field(default_factory=list)  # o que veio da pergunta anterior, para dizer na resposta
    sold: SoldSource | None = None  # os itens vendidos; sem ela, nenhuma análise de vendas
    knowledge: bool = False  # se esta instalação usa a base técnica e a biblioteca
    erp: bool = False  # se esta instalação consulta os outros módulos do Bling
    embedder: Embedder | None = None  # a busca por significado, se houver um modelo neste computador
    web: WebSearch | None = None  # a internet, se quem opera o servidor a ligou
    policy: WebPolicy | None = None  # o que o proprietário decidiu sobre ela

    def earlier(self, found: "_Continues") -> Lookup | None:
        """A consulta que esta continua, se o modelo entendeu que continua uma."""
        return self.before.lookup if found.continua else None


# --- respostas prontas -----------------------------------------------------------------------

_ASK = {
    "periodo": "Consulto um período por vez. Qual devo consultar? Informe a data inicial e a final com o ano, por "
    "exemplo: "
    "“entre 1 e 7 de dezembro de 2026”.",
    "produto": "Qual produto? Informe o código ou ao menos três letras da descrição.",
    "unidade": "De qual unidade? Informe o nome dela.",
    "situacao": "Quais situações? Posso separar as que contam no total, as em aberto e as canceladas.",
    "pagina": "Qual página? Informe o número dela, por exemplo: “página 2”.",
    "limite": f"Quantos pedidos por página? Informe um número de 1 a {MAX_LIMIT}.",
    "consulta": "Você quer a lista de pedidos ou o total das vendas? Informe também o período, com o ano.",
}
SPOKEN = {
    Relative.TODAY: "hoje",
    Relative.WEEK: "esta semana",
    Relative.MONTH: "este mês",
    Relative.YESTERDAY: "ontem",
    Relative.LAST_WEEK: "semana passada",
    Relative.LAST_MONTH: "mês passado",
}
ONE_STATUS = "O total segue a regra da empresa e não separa uma situação. Posso listar os pedidos por situação."


OTHER_QUESTION = (
    "Essa pergunta pede uma análise de produtos, e não esta consulta. Diga o que comparar ou listar, e de qual período."
)
LOST = "Você não tem mais acesso aos dados da consulta anterior. Faça a pergunta inteira de novo."


def clarify(text: str, waiting: Lookup | None = None) -> Outcome:
    """`waiting` é o que já se sabe da consulta: a próxima mensagem pode trazer só o que faltou."""
    return Outcome(Whole(Kind.CLARIFY, text, {"consulta": waiting.stored()} if waiting else None))


def refuse(text: str) -> Outcome:
    return Outcome(Whole(Kind.REFUSED, text))


# --- o que o modelo pode propor ----------------------------------------------------------------


class _Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Continues(_Arguments):
    continua: bool
    unidade: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)] | None


class _Period(_Continues):
    data_inicial: IsoDate | None
    data_final: IsoDate | None
    periodo: Annotated[Relative | None, Field(strict=False)]


class _Orders(_Period):
    grupo: Annotated[StatusGroup, Field(strict=False)] | Literal["todas"] | None
    pagina: Annotated[int, Field(ge=1, le=10_000)] | None
    limite: Annotated[int, Field(ge=1, le=MAX_LIMIT)] | None


class _Total(_Period):
    pass


class _Product(_Continues):
    codigo: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)] | None
    descricao: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)] | None


class _Analysis(_Period):
    operacoes: Annotated[list[Annotated[Operation, Field(strict=False)]], Field(max_length=len(Operation))]
    medida: Annotated[Metric | None, Field(strict=False)] = None
    quantos: int | None = None
    base_inicial: IsoDate | None = None
    base_final: IsoDate | None = None
    base_periodo: Annotated[Relative | None, Field(strict=False)] = None
    codigos: Annotated[
        list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]],
        Field(max_length=meaning.MAX_TOP),
    ] = []
    referencia: Annotated[Refers | None, Field(strict=False)] = None
    posicao: int | None = None
    prazo_dias: int | None = None
    data_inicial: IsoDate | None = None
    data_final: IsoDate | None = None
    periodo: Annotated[Relative | None, Field(strict=False)] = None


class _Technical(_Arguments):
    continua: bool
    assunto: Annotated[About, Field(strict=False)]
    codigo: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)] | None = None
    outro_codigo: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)] | None = None
    modelo: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)] | None = None
    marca: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)] | None = None
    etiqueta: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)] | None = None
    erro: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30)] | None = None
    descricao: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)] | None = None


class _Library(_Arguments):
    continua: bool = False
    texto: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)] | None = None


class _Web(_Arguments):
    continua: bool = False


class _Erp(_Period):
    assunto: Annotated[Topic, Field(strict=False)]
    data_inicial: IsoDate | None = None
    data_final: IsoDate | None = None
    periodo: Annotated[Relative | None, Field(strict=False)] = None


MissingPart = Literal["periodo", "produto", "unidade", "situacao"]


class _Missing(_Arguments):
    falta: MissingPart


class _Guide(_Arguments):
    tema: Annotated[guidance.Topic, Field(strict=False)]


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


_CONTINUES = {
    "continua": {
        "type": "boolean",
        "description": "true só se a mensagem continua a consulta anterior, como em “e os cancelados?” ou “e na outra "
        "unidade?”. Deixe null o que ela não mudou: a aplicação completa.",
    },
    "unidade": _text("O nome da unidade como a pessoa escreveu, “outra” se ela disse a outra, ou null."),
}
_DATES = {
    **_CONTINUES,
    "data_inicial": _text("Primeiro dia, em YYYY-MM-DD. null se a mensagem não informar dia, mês e ano."),
    "data_final": _text("Último dia, incluído, em YYYY-MM-DD. null se a mensagem não informar dia, mês e ano."),
    "periodo": _choice(
        [one.value for one in Relative],
        "Só se a pessoa disser hoje, ontem, esta semana, a semana passada, este mês ou o mês passado. As datas ficam "
        "null: quem as calcula é a aplicação.",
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


async def _place(asked: Asked, found: _Continues, permission: Permission, waiting: Lookup) -> Place | Outcome | None:
    """A unidade pedida, entre as que a pessoa alcança agora. A da consulta anterior é conferida de novo."""
    earlier = asked.earlier(found)
    previous = earlier.unit if earlier else None
    if found.unidade is None and heard.everywhere(asked.message):
        return None
    known = await places(asked.use.database, asked.who, permission)
    if found.unidade is None:
        if heard.names_a_unit(asked.message, [one.name for one in known]):  # dita, e o modelo não a levou
            separate = waiting.tool in (PRODUCT, ANALYSIS)
            return clarify(which(known), waiting) if separate else refuse(UNIT_NOT_SEPARATED)
        if previous is None:
            return None
        if same := next((one for one in known if one.id == previous), None):
            asked.reused.append("unidade")
            return same
        return clarify("A unidade da pergunta anterior não está mais entre as suas. Diga qual unidade.", waiting)
    chosen = pick(known, found.unidade, asked.message, previous)
    return clarify(chosen, waiting) if isinstance(chosen, str) else chosen


async def _dates(asked: Asked, found: _Period, rules: RulesVersion | None = None) -> tuple[date, date] | Outcome:
    """As datas que a pessoa disse, as da consulta que ela continua ou as que a empresa definiu para um nome.

    A aplicação lê a mensagem por conta própria. O que o modelo propôs só vale se for igual ao que ela leu.
    """
    earlier = asked.earlier(found)
    known = (earlier.start, earlier.end) if earlier and earlier.start and earlier.end else None
    said, proposed = heard.read_when(asked.message, known), (found.data_inicial, found.data_final)
    if found.periodo is not None:
        if any(proposed) or said.named is not found.periodo:
            return clarify(_ASK["periodo"])
        named = await periods_of(asked.use, asked.now, rules)
        for one in named.periodos:
            if one.nome is found.periodo:
                return one.data_inicial, one.data_final
        return clarify(f"A empresa ainda não definiu o que é “{SPOKEN[found.periodo]}”. " + _ASK["periodo"])
    if said.time is Time.NONE and known and proposed in ((None, None), known):
        asked.reused.append("período")
        return known
    if said.time is not Time.DATES:
        return clarify(_ASK["periodo"])
    if said.start > said.end:
        return clarify(
            f"A data inicial ({said.start:%d/%m/%Y}) é posterior à final ({said.end:%d/%m/%Y}). Qual é o período certo?"
        )
    if proposed != (said.start, said.end):
        return clarify(_ASK["periodo"])
    if said.borrowed:
        asked.reused.append(said.borrowed)
    return said.start, said.end


_GROUPS = {
    StatusGroup.COUNTED: "As que contam no total",
    StatusGroup.OPEN: "Pedidos em aberto",
    StatusGroup.CANCELLED: "Vendas canceladas",
}


def _changed_rule(asked: Asked, found: _Continues, rules: int) -> list[str]:
    earlier = asked.earlier(found)
    if earlier is None or earlier.rules is None or earlier.rules == rules:
        return []
    return ["A regra da empresa mudou desde a pergunta anterior. Esta resposta usa a regra atual."]


def _detail(
    asked: Asked, source: str, at: datetime, criteria: list[tuple[str, str]], lookup: Lookup, **more: Any
) -> dict[str, Any]:
    if asked.reused:
        criteria = [*criteria, ("Aproveitado da pergunta anterior", ", ".join(asked.reused))]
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


def _looked_up(text: str, detail: dict[str, Any], proof: Proof, table: dict[str, Any] | None = None) -> Outcome:
    """Uma resposta com dados da loja. O que ela exige sai da leitura que a fez, e nunca de outra."""
    return Outcome(Whole(Kind.LOOKUP, text, detail, proof.needs, proof.units, proof=proof), table)


def _waiting(outcome: Outcome, waiting: Lookup) -> Outcome:
    """Uma pergunta feita no meio de uma consulta guarda o que já se sabe dela."""
    return Outcome(replace(outcome.whole, detail={"consulta": waiting.stored()}))


def _same_dates(tool: str, earlier: Lookup | None) -> Lookup:
    """As datas da consulta anterior, com a versão da regra que as deu: sem ela, a próxima resposta não avisaria."""
    return Lookup(tool, earlier.start, earlier.end, rules=earlier.rules) if earlier else Lookup(tool)


def _group(asked: Asked, found: _Orders, earlier: Lookup | None) -> StatusGroup | Outcome | None:
    """As situações que a pessoa disse, ou as da consulta que ela continua."""
    said, before = heard.read_status(asked.message), earlier.group if earlier else None
    if said is Status.UNCLEAR:
        return clarify(_ASK["situacao"])
    if isinstance(said, StatusGroup):
        return said if found.grupo is said else clarify(_ASK["situacao"])
    if isinstance(found.grupo, StatusGroup) and found.grupo is not before:
        return clarify(_ASK["situacao"])  # ninguém falou dessa situação
    if before is None or (found.grupo == "todas" and said is Status.ALL):
        return None
    if found.grupo == "todas" or said is Status.ALL:  # um disse todas, e o outro não
        return clarify(_ASK["situacao"])
    asked.reused.append("situações")
    return before


_OF_SALES = re.compile(r"\b(?:pedidos?|vend\w+|fatur\w+|receitas?|ticket)\b")


def _of_the_other(message: str, before: Before) -> bool:
    """“E as canceladas?” depois das contas fala delas, e não das vendas: as duas têm canceladas."""
    was = before.lookup is not None and before.lookup.tool == ERP
    return was and not _OF_SALES.search(fold(message))


# Têm “pedido” ou “total” na pergunta e não são vendas. Os outros assuntos só as acompanham: “por forma de pagamento”.
_NOT_SALES = frozenset(
    {
        Topic.ATTENTION, Topic.COMPARED, Topic.SUPPLIERS, Topic.PENDING, Topic.RECEIVABLE, Topic.PAYABLE,
        Topic.CONSUMER, Topic.SERVICES, Topic.INVOICES, Topic.PURCHASES, Topic.PROPOSALS, Topic.CASH, Topic.CONTRACTS,
        Topic.SERVICE_ORDERS, Topic.PRODUCTION,
    }
)  # fmt: skip


def _not_of_sales(message: str, before: Before) -> bool:
    """A aplicação leu outro assunto, ou a pergunta continua uma consulta de outro. Vale com a leitura desligada: o
    modelo não pode responder “contas a pagar” com o total de vendas."""
    return _of_the_other(message, before) or erp.read(message).topic in _NOT_SALES


async def _orders(asked: Asked, found: _Orders) -> Outcome:
    if meaning.is_an_analysis(asked.message):
        return clarify(OTHER_QUESTION)
    earlier = asked.earlier(found)
    if _not_of_sales(asked.message, asked.before):
        return clarify(_ASK["consulta"])
    if not (earlier and earlier.tool in (ORDERS, TOTAL)) and not heard.asks_for_orders(asked.message):
        return clarify(_ASK["consulta"])
    group = _group(asked, found, earlier)
    if isinstance(group, Outcome):
        return _waiting(group, _same_dates(ORDERS, earlier))
    for name, agrees in (
        ("pagina", heard.page_agrees(asked.message, found.pagina)),
        ("limite", heard.limit_agrees(asked.message, found.limite)),
    ):
        if not agrees:
            return clarify(_ASK[name])
    waiting = replace(_same_dates(ORDERS, earlier), group=group)
    place = await _place(asked, found, Permission.VIEW_ORDERS, waiting)
    if isinstance(place, Outcome):
        return place
    if place:
        return refuse(UNIT_NOT_SEPARATED)
    # Uma leitura só: "semana passada" e o grupo saem da mesma versão. Datas escritas, sem grupo, não têm regra.
    rules: RulesVersion | None = await asked.use.rules() if group or found.periodo else None
    dates = await _dates(asked, found, rules)
    if isinstance(dates, Outcome):
        return _waiting(dates, Lookup(ORDERS, group=group))
    seen = Witness(asked.use, asked.still)
    page = await orders_of(seen, *dates, found.pagina or 1, found.limite or SHOWN_ORDERS, grupo=group, planned=rules)
    criteria = [("Período", period(*dates)), ("Data", "Data do pedido"), ("Lojas", "Todas as lojas somadas")]
    if group:
        criteria.append(("Situações", _GROUPS[group]))
    inherited = earlier.rules if earlier and dates == (earlier.start, earlier.end) else None
    lookup = Lookup(ORDERS, *dates, group=group, rules=rules.number if rules else inherited)
    warnings = [*([page.aviso] if page.aviso else []), *(_changed_rule(asked, found, rules.number) if rules else [])]
    detail = _detail(asked, "Bling", asked.now, criteria, lookup, avisos=warnings)
    text = describe_page(page)
    if group:
        text = f"{_GROUPS[group]}: {text[0].lower()}{text[1:]}"
    return _looked_up(text, detail, Proof(Permission.VIEW_ORDERS, seen.generation), _orders_table(page))


async def _total(asked: Asked, found: _Total) -> Outcome:
    if meaning.is_an_analysis(asked.message):
        return clarify(OTHER_QUESTION)
    earlier = asked.earlier(found)
    if _not_of_sales(asked.message, asked.before):
        return clarify(_ASK["consulta"])
    if not (earlier and earlier.tool == TOTAL) and not heard.asks_for_a_total(asked.message):
        return clarify(_ASK["consulta"])
    if heard.read_status(asked.message) not in (Status.NONE, Status.ALL, StatusGroup.COUNTED):
        return clarify(ONE_STATUS)
    place = await _place(asked, found, Permission.VIEW_REVENUE, _same_dates(TOTAL, earlier))
    if isinstance(place, Outcome):
        return place
    if place:
        return refuse(UNIT_NOT_SEPARATED)
    rules = await asked.use.rules()  # uma vez: as datas de "semana passada" e a soma saem da mesma versão
    dates = await _dates(asked, found, rules)
    if isinstance(dates, Outcome):
        return _waiting(dates, Lookup(TOTAL))
    seen = Witness(asked.use, asked.still)
    total: SalesTotalResponse = await total_of(seen, *dates, planned=rules)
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
    warnings += _changed_rule(asked, found, total.regra.versao)
    lookup = Lookup(TOTAL, *dates, rules=total.regra.versao)
    detail = _detail(asked, "Bling", total.calculado_em, criteria, lookup, avisos=warnings)
    return _looked_up(describe_total(total), detail, Proof(Permission.VIEW_REVENUE, seen.generation))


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
    return f"{name}. Disponível no estoque consultado: {quantity(one.estoque)}."


async def _same_account(asked: Asked, generation: int) -> Outcome | None:
    """O que foi citado antes só vale na conta em que foi lido: em outra, o mesmo código ou ID pode ser outra peça."""
    now = await deposit_scope(asked.use.database, asked.who, Permission.VIEW_STOCK)
    if now.generation == generation:
        return None
    return clarify("A conta do Bling mudou desde a pergunta anterior. " + _ASK["produto"])


def _said_now(asked: Asked, earlier: Lookup) -> bool:
    """Repetido pela pessoa nesta mensagem, o critério não é mais o da outra conta: é um pedido novo."""
    if earlier.by is SearchBy.CODE:
        return heard.code_was_said(earlier.text, asked.message)
    return heard.description_was_said(earlier.text, asked.message)


async def _which_product(asked: Asked, found: _Product) -> tuple[SearchBy, str, int | None] | Outcome:
    """O código ou a descrição que a pessoa escreveu, agora ou na consulta que ela continua.

    O número é a conexão em que a consulta continuada foi feita, e a única em que esta pode ser. None: a pessoa disse
    o produto agora.
    """
    earlier = asked.earlier(found)
    if found.codigo is None and found.descricao is None and earlier and earlier.by and earlier.text:
        known = await places(asked.use.database, asked.who, Permission.VIEW_STOCK)
        names = [found.unidade or "", *(one.name for one in known)]
        if not heard.only_the_same_product(asked.message, earlier.text, names):
            return clarify(_ASK["produto"])  # a mensagem fala de outra coisa, e o modelo não a levou
        if _said_now(asked, earlier):
            return earlier.by, earlier.text, None
        if earlier.generation is not None and (changed := await _same_account(asked, earlier.generation)):
            return changed
        asked.reused.append("produto")
        return earlier.by, earlier.text, earlier.generation
    if (found.codigo is None) == (found.descricao is None):
        return clarify(_ASK["produto"])
    if found.codigo:
        said = found.codigo in asked.codes or heard.code_was_said(found.codigo, asked.message)
        return (SearchBy.CODE, found.codigo, None) if said else clarify(_ASK["produto"])
    same = earlier and earlier.by is SearchBy.DESCRIPTION and earlier.text == found.descricao
    if same and heard.only_the_same_product(asked.message, earlier.text) and not _said_now(asked, earlier):
        if earlier.generation is not None and (changed := await _same_account(asked, earlier.generation)):
            return changed
        asked.reused.append("produto")
        return SearchBy.DESCRIPTION, found.descricao, earlier.generation
    if not heard.description_was_said(found.descricao, asked.message, asked.confirmed):
        return clarify(_ASK["produto"])
    return SearchBy.DESCRIPTION, found.descricao, None


async def _product(asked: Asked, found: _Product) -> Outcome:
    if asked.products is None:
        return refuse(NO_SOURCE)
    if meaning.is_an_analysis(asked.message):
        return clarify(OTHER_QUESTION)
    chosen = await _which_product(asked, found)
    if isinstance(chosen, Outcome):
        return chosen
    by, text, generation = chosen
    waiting = Lookup(PRODUCT, by=by, text=text, generation=generation)
    place = await _place(asked, found, Permission.VIEW_STOCK, waiting)
    if isinstance(place, Outcome):
        return place
    source, unit = asked.products, place.id if place else None
    scope = partial(deposit_scope, asked.use.database, asked.who, Permission.VIEW_STOCK, unit=unit)

    async def search(bling: BlingReading) -> Found:
        return await find_products(bling, source, scope, by, text, 1, SHOWN_PRODUCTS, unit)

    seen = Witness(asked.use, asked.still, generation)  # a conta pode mudar depois da comparação e antes da leitura
    found_now = await seen.run(Permission.VIEW_STOCK, search)
    result = found_now.response
    criteria = [("Código" if by is SearchBy.CODE else "Descrição", text), ("Depósitos", result.escopo)]
    warnings = [*result.avisos, *(["Os saldos têm mais de 15 minutos."] if result.defasado else [])]
    if technical.asks_if_it_fits(asked.message):
        warnings.append("Isto é o estoque da loja, e não diz se a peça serve no aparelho.")
    detail = _detail(
        asked,
        result.fonte,
        result.estoque_em or asked.now,
        criteria,
        Lookup(PRODUCT, by=by, text=text, unit=unit, generation=seen.generation),
        avisos=warnings,
        simulada=result.simulada,
    )
    table = {
        "titulo": f"Produtos para “{text}”",
        "colunas": ["Código", "Descrição", "Disponível"],
        "linhas": [[one.codigo, one.descricao, quantity(one.estoque)] for one in result.produtos],
        "nota": "Há mais produtos. Veja em Produtos." if result.tem_mais else None,
    }
    proof = Proof(Permission.VIEW_STOCK, seen.generation, found_now.scope, unit)
    return _looked_up(_describe_products(result, text), detail, proof, table if result.produtos else None)


# --- análise de produtos ---------------------------------------------------------------------------

NO_SALES = (
    "A análise de produtos vendidos ainda não está disponível: o Teseu ainda não comprovou como o Bling informa os "
    "itens das vendas."
)
_ON_STOCK = (Operation.STOCK, Operation.PURPOSE)
_YES = re.compile(r"\W*(?:sim|pode|pode ser|isso|claro|ok|quero|por favor|\W)+\W*")
_NO = re.compile(r"\W*nao\b.{0,20}")
_DIFFERENT = {
    "operations": planning.QUESTIONS[Waits.WHAT],
    "metric": planning.QUESTIONS[Waits.METRIC],
    "top": f"Quantos produtos devo mostrar, de 1 a {meaning.MAX_TOP}?",
    "when": planning.QUESTIONS[Waits.PERIOD],
    "base": planning.QUESTIONS[Waits.PERIODS],
    "horizon": planning.QUESTIONS[Waits.HORIZON],
}


def _proposed(found: _Analysis) -> Meaning | None:
    """A leitura do modelo no mesmo formato da nossa. Nada, se ela disser um período de dois jeitos."""
    spans = []
    for named, start, end in (
        (found.periodo, found.data_inicial, found.data_final),
        (found.base_periodo, found.base_inicial, found.base_final),
    ):
        if (named and (start or end)) or (start is None) != (end is None):
            return None
        kind = Time.NAMED if named else Time.DATES if start else Time.NONE
        spans.append(When(kind, start, end, named))
    base = None if spans[1].time is Time.NONE else spans[1]
    return Meaning(
        tuple(found.operacoes), found.medida, found.quantos, spans[0], base, tuple(found.codigos), found.referencia,
        found.posicao, None, found.prazo_dias,
    )  # fmt: skip


async def _span(asked: Asked, when: When | None, read: Meaning, rules: RulesVersion) -> tuple[date, date] | None:
    if when is None or when.time is Time.NONE:
        return None
    if when.time is Time.DATES:
        return when.start, when.end
    for one in (await periods_of(asked.use, asked.now, rules)).periodos:
        if one.nome is when.named:
            return one.data_inicial, one.data_final
    text = f"A empresa ainda não definiu o que é “{SPOKEN[when.named]}”. {planning.QUESTIONS[Waits.PERIOD]}"
    raise Ask(text, planning.waiting_for(Waits.PERIOD, read))


async def _understood(asked: Asked, found: _Analysis, names: list[str]) -> Meaning:
    """A leitura que vale: a da aplicação, se a do modelo for igual."""
    earlier = asked.earlier(found)
    known = (earlier.start, earlier.end) if earlier and earlier.start and earlier.end else None
    text, proposed = meaning.without_units(asked.message, names), _proposed(found)
    if earlier and earlier.waits == Waits.HORIZON:
        text = meaning.as_horizon(text)
    agreed = earlier is not None and earlier.waits == Waits.AVERAGE and _YES.fullmatch(fold(asked.message))
    read = meaning.read("pela média por dia" if agreed else text, known)
    if not read.confirmed:
        raise planning.doubted(read)
    if proposed is None:
        raise Ask(planning.QUESTIONS[Waits.PERIOD], planning.waiting_for(Waits.PERIOD, read))
    # Repetir o que a consulta anterior já tinha não é discordar: o histórico que o modelo vê traz os critérios dela.
    # O que vale é sempre a nossa leitura com o nosso contexto, e nunca a cópia dele.
    if earlier:
        for name, before in (
            ("operations", earlier.operations), ("codes", earlier.codes), ("metric", earlier.metric),
            ("top", earlier.top), ("horizon", earlier.horizon),
        ):  # fmt: skip
            if not getattr(read, name) and getattr(proposed, name) == before:
                proposed = replace(proposed, **{name: getattr(read, name)})
    if agreed and not proposed.operations:
        proposed = replace(proposed, operations=read.operations)
    if known and read.when.time is Time.NONE and (proposed.when.start, proposed.when.end) == known:
        proposed = replace(proposed, when=read.when)
    if other := meaning.differs(proposed, read):
        raise Ask(_DIFFERENT.get(other[0], planning.QUESTIONS[Waits.PRODUCT]))
    if any(not heard.code_was_said(one, asked.message) for one in proposed.codes):
        raise Ask(planning.QUESTIONS[Waits.PRODUCT])
    if read.when.borrowed:
        asked.reused.append(read.when.borrowed)
    return replace(read, codes=proposed.codes)  # como foi escrito: um código diferencia maiúsculas


async def _analysis(asked: Asked, found: _Analysis) -> Outcome:
    earlier = asked.earlier(found)
    if earlier and earlier.waits == Waits.AVERAGE and _NO.fullmatch(fold(asked.message)):
        return clarify(planning.QUESTIONS[Waits.PERIODS])
    try:
        return await _analysed(asked, found)
    except Ask as ask:
        outcome = clarify(ask.text, ask.known)
        if ask.known and ask.known.sales:  # uma lista tirada das vendas continua exigindo quem as vê
            outcome = Outcome(replace(outcome.whole, needs=Permission.VIEW_REVENUE))
        return outcome
    except analysis.Stop as stop:
        return clarify(stop.text)


async def _analysed(asked: Asked, found: _Analysis) -> Outcome:
    earlier = asked.earlier(found)
    units = [one.name for one in await places(asked.use.database, asked.who, Permission.VIEW_STOCK)]
    read = await _understood(asked, found, units)
    does = {*(read.operations or (earlier.operations if earlier else ()))}
    if does & {*meaning.SALES, Operation.COVER}:
        if reason := refusal(await asked.use.access(), Permission.VIEW_REVENUE):
            return refuse(reason)
    elif does and read.when.time is not Time.NONE:
        return clarify(
            "O estoque e as orientações são os de agora, sem período. Se quer as vendas, diga o que mostrar."
        )
    rules = await asked.use.rules()  # uma vez: o período, a medida e a conta saem da mesma versão
    ranking = rules.policy.mais_vendidos_por
    where = found.unidade is not None or heard.names_a_unit(asked.message, units)
    everywhere = heard.everywhere(asked.message)
    spans = await _span(asked, read.when, read, rules), await _span(asked, read.base, read, rules)
    # "Semana passada" dita antes de uma pergunta nossa ainda não apareceu em resposta nenhuma. Com outra regra, ela
    # pode ser outra semana: as datas guardadas não servem.
    changed = bool(earlier and earlier.rules not in (None, rules.number))
    stale = changed and earlier.waits and earlier.start
    before = replace(earlier, start=None, end=None, base=None, rules=None) if stale else earlier
    try:
        plan = planning.complete(
            read, spans, before, Metric(ranking) if ranking else None, elsewhere=where or everywhere
        )
    except Ask as ask:
        text = f"{ask.text} A regra da empresa mudou desde a pergunta anterior." if changed else ask.text
        # Só datas escritas agora não dependem da regra. As outras guardadas vieram dela, nesta mensagem ou em outra.
        written = {
            span for one, span in zip((read.when, read.base), spans, strict=True) if one and one.time is Time.DATES
        }
        if (known := ask.known) and known.start and {(known.start, known.end), known.base} - {None} - written:
            raise Ask(text, replace(known, rules=rules.number)) from None
        raise Ask(text, ask.known) from None
    access, needs = await asked.use.access(), _needed(plan)
    if plan.sales and refusal(access, Permission.VIEW_REVENUE):
        return clarify(LOST)
    if reason := next((said for one in needs if (said := refusal(access, one))), None):
        return refuse(reason)
    if plan.reads_sales and asked.sold is None:
        return refuse(NO_SALES)
    if Permission.VIEW_STOCK in needs and asked.products is None:
        return refuse(NO_SOURCE)
    place = None
    if plan.reads_sales and where:
        return refuse(UNIT_NOT_SEPARATED)
    if not plan.reads_sales:
        place = await _place(asked, found, Permission.VIEW_STOCK, earlier or Lookup(ANALYSIS))
        if isinstance(place, Outcome):
            return place
    unit = place.id if place else None
    scope = partial(deposit_scope, asked.use.database, asked.who, Permission.VIEW_STOCK, unit=unit)
    # Uma consulta que parou em uma pergunta antes de ler algo não tem conta: o código ainda é só o que a pessoa disse.
    cited = plan.products or (plan.search and earlier.generation is not None)
    if cited and earlier.generation != (await scope()).generation:
        return clarify(  # em outra conta, a mesma identidade ou o mesmo código pode ser outra peça
            "A conta do Bling mudou desde a pergunta anterior. " + planning.QUESTIONS[Waits.PRODUCT]
        )
    # A conta que acabou de ser comparada pode mudar antes da leitura: a consulta só sai na mesma.
    seen = Witness(asked.use, asked.still, earlier.generation if cited else None)
    done = await analysis.carry_out(plan, seen, analysis.Sources(asked.products, asked.sold, scope, unit, rules))
    asked.reused.extend(plan.reused)
    text, table, warnings = analysis.describe(plan, done)
    if plan.earlier and Operation.RANK in plan.operations and "análise" in plan.reused:
        warnings.append(
            "A lista foi refeita para este período. Para ver os produtos da lista anterior, pergunte quanto eles "
            "venderam."
        )
    if done.rules:
        warnings += _changed_rule(asked, found, done.rules.number)
    if done.stock and done.stock.stale:
        warnings.append("Os saldos têm mais de 15 minutos.")
    rows = done.rows[: meaning.MAX_TOP]
    base = plan.base or plan.earlier
    lookup = Lookup(
        ANALYSIS, *(plan.span or (None, None)), unit=unit, rules=done.rules.number if done.rules else None,
        generation=seen.generation, operations=plan.operations, metric=plan.metric, top=plan.top, base=base,
        products=rows, focus=done.focus, among=plan.restricted, horizon=plan.horizon,
        sales=plan.sales or plan.reads_sales,
    )  # fmt: skip
    from_stock = Permission.VIEW_STOCK in needs
    used = [one for one, needed in ((asked.sold, plan.reads_sales), (asked.products, from_stock)) if needed]
    detail = _detail(
        asked, " e ".join(one.name for one in used), (done.stock and done.stock.read_at) or asked.now,
        analysis.criteria(plan, done), lookup, avisos=warnings, simulada=any(one.simulated for one in used),
    )  # fmt: skip
    proof = Proof(
        needs if len(needs) > 1 else needs[0], seen.generation, done.scope, unit,
        rules=done.rules.number if done.rules else None,
    )  # fmt: skip
    return _looked_up(text, detail, proof, table)


def _needed(plan: planning.Plan) -> tuple[Permission, ...]:
    """Todas as que a resposta usa. Uma lista tirada das vendas leva a dela mesmo quando só o estoque é lido."""
    needs = [Permission.VIEW_REVENUE] if plan.reads_sales or plan.sales else []
    if plan.restricted or {*plan.operations} & {*planning.STOCKED, Operation.PURPOSE}:
        needs.append(Permission.VIEW_STOCK)
    return tuple(needs)


def _analysis_spec(access: Access, products: ProductSource | None, sold: SoldSource | None) -> ToolSpec | None:
    """Só com as operações que a pessoa pode pedir e a instalação sabe fazer."""
    sales = sold is not None and refusal(access, Permission.VIEW_REVENUE) is None
    stock = products is not None and refusal(access, Permission.VIEW_STOCK) is None
    known = [
        one for one in Operation if (sales or one in _ON_STOCK) and (stock or one not in (*_ON_STOCK, Operation.COVER))
    ]
    if not known:
        return None
    properties: dict[str, Any] = {
        **_CONTINUES,
        "operacoes": {
            "type": "array",
            "items": {"type": "string", "enum": [one.value for one in known]},
            "description": "O que a mensagem pede agora. Vazia se ela só muda um critério da análise anterior.",
        },
        "codigos": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Os códigos escritos na mensagem, iguais, ou vazia.",
        },
        "referencia": _choice(
            [one.value for one in Refers],
            "lista: “esses três”, “deles”. posicao: “o segundo”. destaque: “dele”, “essa peça”. null se ela não "
            "falar de um produto já citado.",
        ),
        "posicao": {"type": ["integer", "null"], "description": "2 para “o segundo”, -1 para “o último”, ou null."},
    }
    if sales:
        dates = {name: value for name, value in _DATES.items() if name not in _CONTINUES}
        properties |= {
            **dates,
            "base_inicial": _text("Em uma comparação, o primeiro dia do segundo período dito, ou null."),
            "base_final": _text("O último dia do segundo período dito, ou null."),
            "base_periodo": _choice([one.value for one in Relative], "O segundo período, se foi dito pelo nome."),
            "medida": _choice([one.value for one in Metric], "Só se a pessoa disser por quantidade ou por valor."),
            "quantos": {"type": ["integer", "null"], "description": "O tamanho da lista pedida, ou null."},
            "prazo_dias": {
                "type": ["integer", "null"],
                "description": "Por quantos dias o estoque precisa durar, ou null. Uma semana são 7.",
            },
        }
    about = "Analisa os produtos vendidos da empresa toda e o estoque deles" if sales else "Informa sobre produtos"
    return ToolSpec(
        ANALYSIS,
        f"{about}, em uma ou mais operações da mesma mensagem. Leva só o que a pessoa disse: a aplicação completa com "
        "a conversa, calcula e pergunta o que faltar. " + _NO_GUESS,
        _schema(**properties),
    )


# --- base técnica ----------------------------------------------------------------------------------

_CONFIDENCE = {
    State.CONFIRMED: "Verificada: há um registro para exatamente este caso",
    State.CONDITIONAL: "Verificada, com a condição descrita",
    State.FOUND: "Registros verificados",
    State.UNPROVEN: "Sem prova na base",
}


async def _technical(asked: Asked, found: _Technical) -> Outcome:
    """O modelo só aponta os códigos. Se uma peça serve, quem decide são os registros, em app/knowledge/answers.py."""
    if not asked.knowledge:
        return refuse(technical.OUT_OF_USE)
    if asked.still is not None:
        await asked.still()
    started = time.monotonic()
    proposed = technical.Proposed(
        found.assunto, found.codigo, found.outro_codigo, found.modelo, found.marca, found.etiqueta, found.erro,
        found.descricao,
    )  # fmt: skip
    earlier = asked.before.lookup if found.continua else None
    async with company_transaction(asked.use.database, asked.who) as operation:
        publication = await current(operation.session, Channel.VERIFIED)
        if publication is None:
            return refuse(technical.OUT_OF_USE)
        shelf = Published(operation.session, publication)
        proposed = await technical.settled(asked.message, shelf, proposed)
        read = technical.understood(
            asked.message, proposed, earlier, await shelf.brands(), asked.confirmed, first=asked.before.lookup is None
        )
        if read.asked is None:
            return clarify(read.ask)
        if read.asked.about is About.VOLTAGE and not read.asked.model and not read.asked.part:
            return await _guide(asked, _Guide(tema=guidance.Topic.VOLTAGE))
        answer = await answers.answer(shelf, read.asked)
    about = read.asked.about
    # Só o assunto e o resultado: nem o código, nem quem perguntou.
    logger.info("Base técnica: %s, %s, %.0f ms.", about, answer.state, (time.monotonic() - started) * 1000)
    lookup = Lookup(
        TECHNICAL, by=SearchBy.CODE if read.asked.part else None, text=read.asked.part, waits=answer.waits,
        technical=technical.kept(read.asked),
    )  # fmt: skip
    if answer.state is State.MISSING:
        return clarify(answer.text, lookup)
    asked.reused.extend(read.reused)
    criteria = [
        *technical.criteria(read.asked),
        ("Confiança", _CONFIDENCE[answer.state]),
        *answer.evidence,
        ("Publicação da base", f"{publication.published_at:%d/%m/%Y}, válida até {publication.expires_at:%d/%m/%Y}"),
    ]
    warnings = [*answer.warnings, *read.warnings]
    text, table, source, simulated = answer.text, answer.table, "Base técnica", publication.synthetic
    proof = Proof(Permission.USE_CHAT, None, base=publication.id)
    if technical.asks_source(asked.message):
        text = f"{text} {_sources(answer)}"
    stock = technical.wants_stock(asked.message)
    if stock and answer.parts:
        store = await _in_stock(asked, answer.parts)
        warnings += store.warnings
        if store.proof is not None:
            text, table = f"{text} {store.text}", store.beside(table)
            source, simulated = f"Base técnica e {store.source}", simulated or store.simulated
            criteria.append(("Estoque dos depósitos", store.scope))
            proof = replace(store.proof, base=publication.id)
    elif stock:
        warnings.append("Sem uma peça registrada para este caso, não há o que procurar no estoque.")
    if technical.asks_money(asked.message):
        warnings.append("Preço e vendas não vêm da base técnica. Pergunte sobre eles em outra mensagem.")
    detail = _detail(
        asked, source, asked.now, criteria, lookup, avisos=warnings, simulada=simulated, base=str(publication.id),
    )  # fmt: skip
    done = _looked_up(text, detail, proof, table)
    return await _or_outside(done, asked) if answer.state is State.UNPROVEN else done


def _sources(answer: answers.Answer) -> str:
    where = list(dict.fromkeys(place for _, place in answer.evidence))
    if not where:
        return "Nenhum registro sustenta uma afirmação aqui: foi por isso que eu não confirmei."
    return f"O que sustenta isto: {'; '.join(where[:5])}."


@dataclass(frozen=True)
class _Store:
    """O que a loja tem das peças que a base apontou. Dois assuntos na mesma resposta, e cada um com a sua fonte."""

    text: str = ""
    warnings: tuple[str, ...] = ()
    found: Mapping[str, tuple[str, str | None]] = field(default_factory=dict)  # código: (no cadastro, disponível)
    source: str = ""
    scope: str = ""
    simulated: bool = False
    proof: Proof | None = None

    def beside(self, table: dict[str, Any] | None) -> dict[str, Any]:
        """Ao lado das peças da base, se elas já estão em uma tabela. Senão, uma só com o estoque."""
        extra = ["No cadastro da loja", "Disponível na loja"]
        if table and table["colunas"][0] == "Código":
            rows = [[*row, *self.found.get(row[0], ("Não consultado", None))] for row in table["linhas"]]
            return table | {"colunas": [*table["colunas"], *extra], "linhas": rows}
        rows = [[code, *shown] for code, shown in self.found.items()]
        return {"titulo": "No estoque da loja", "colunas": ["Código", *extra], "linhas": rows, "nota": None}


async def _in_stock(asked: Asked, parts: tuple[str, ...]) -> _Store:
    """O estoque das peças apontadas, pelo código exato. Uma falha aqui não derruba a resposta técnica."""
    if reason := refusal(await asked.use.access(), Permission.VIEW_STOCK):
        return _Store(warnings=(f"Não mostrei o estoque. {reason}",))
    if asked.products is None:
        return _Store(warnings=(NO_SOURCE,))
    source, codes = asked.products, parts[:MOST_IN_STOCK]
    scope = partial(deposit_scope, asked.use.database, asked.who, Permission.VIEW_STOCK, unit=None)

    async def search(bling: BlingReading) -> list[Found]:
        return [await find_products(bling, source, scope, SearchBy.CODE, one, 1, SHOWN_PRODUCTS, None) for one in codes]

    seen = Witness(asked.use, asked.still)
    try:
        found = await seen.run(Permission.VIEW_STOCK, search)
    except QueryFailed as exc:
        return _Store(warnings=(f"Não mostrei o estoque. {exc.shown}",))
    if any(one.scope != found[0].scope for one in found):  # as somas não seriam do mesmo lugar
        return _Store(warnings=("Não mostrei o estoque: os depósitos mudaram durante a consulta. Pergunte de novo.",))
    rows: dict[str, tuple[str, str | None]] = {}
    warnings = dict.fromkeys(text for one in found for text in one.response.avisos)
    for code, one in zip(codes, found, strict=True):
        products = one.response.produtos
        if not products:
            rows[code] = ("Nenhum produto com este código", None)
        elif len(products) > 1:
            rows[code] = (f"{len(products)} produtos com este código. Veja em Produtos", None)
        else:
            rows[code] = (products[0].descricao, quantity(products[0].estoque))
    if any(one.response.defasado for one in found):
        warnings["Os saldos têm mais de 15 minutos."] = None
    if len(parts) > len(codes):
        warnings[f"Só consultei o estoque das {MOST_IN_STOCK} primeiras peças."] = None
    warnings["O código do cadastro é da loja: confira se o produto é mesmo a peça da base, com a mesma marca."] = None
    known = sum(bool(one.response.produtos) for one in found)
    text = (
        "Na loja, nenhum produto está cadastrado com esses códigos. Isso não quer dizer que a peça não exista."
        if not known
        else f"Na loja, {known} de {len(codes)} desses códigos {'está' if known == 1 else 'estão'} no cadastro."
    )
    first = found[0].response
    proof = Proof((Permission.USE_CHAT, Permission.VIEW_STOCK), seen.generation, found[0].scope)
    return _Store(text, tuple(warnings), rows, first.fonte, first.escopo, first.simulada, proof)


# --- os outros módulos do Bling ---------------------------------------------------------------------

ONE_TOPIC = "Consulto um assunto e uma situação por vez. Qual devo consultar primeiro?"
_WHO = "Qual nome devo procurar? Escreva entre aspas, por exemplo: contato “Maria”."
_YEAR = timedelta(days=erp_answers.YEAR)
ROLLING = (
    "Não entendi o período. Escreva a pergunta de novo com a data inicial e a final, por exemplo: “de 1 a 30 de "
    "dezembro de 2026”. Também entendo “ontem”, “este mês” e “mês passado”."
)


def about_time(read: erp.Reading) -> bool:
    """“Últimos 30 dias” ou “desde o dia 1”. A pergunta não fica esperando: o resto dela também não foi entendido."""
    return erp.ABOUT[read.topic].span is erp.Span.ASKED and heard.read_when(read.left).time is Time.UNCLEAR


async def _erp(asked: Asked, found: _Erp) -> Outcome:
    """O modelo só aponta o assunto. O que consultar, a aplicação lê na mensagem; a conta e o texto também são dela."""
    if not asked.erp:
        return refuse(NOT_ON)
    earlier = asked.earlier(found)
    kept = dict(earlier.erp) if earlier and earlier.tool == ERP else {}
    message = asked.message
    if kept and earlier.waits == Waits.HORIZON:  # “15 dias”, ou só “15”, responde ao que foi perguntado
        message = meaning.as_horizon(message)
    read = erp.read(message, Topic(kept["assunto"]) if kept else None)
    if read.topic is None:
        return clarify("O que devo consultar no Bling? Por exemplo: contas a receber, notas fiscais ou compras.")
    if read.several:
        return clarify(ONE_TOPIC)
    if read.unknown and about_time(read):
        return clarify(ROLLING)
    if read.unknown:
        return clarify(
            f"Não sei separar esta consulta por “{'”, “'.join(read.unknown[:3])}”. Peça sem isso, ou veja no Bling."
        )
    if read.topic is not found.assunto:
        return clarify(ONE_TOPIC)
    about, access = erp.ABOUT[read.topic], await asked.use.access()
    for one in about.needs:
        if reason := refusal(access, one) or (None if erp.holds(access, [one]) else NO_UNITS_YET):
            return refuse(reason)
    read, reused = erp.merged(read, kept)
    if reused:
        asked.reused.append("critérios")
    read = erp.everything(read)
    if doubt := erp.doubt(read):
        return clarify(doubt, Lookup(ERP, erp=tuple(erp.kept(replace(read, side=None, dated=None)).items())))
    waiting = Lookup(ERP, erp=tuple(erp.kept(read).items()))
    known = await places(asked.use.database, asked.who, Permission.USE_CHAT)
    if found.unidade or heard.names_a_unit(asked.message, [one.name for one in known]):
        return refuse(UNIT_NOT_SEPARATED)
    if read.topic is Topic.CONTACTS and not read.text:
        return clarify(_WHO)
    stocked = read.topic in (Topic.BUY, Topic.RUNNING_OUT)
    if stocked and asked.sold is None:
        return refuse(NO_SALES)
    if stocked and asked.products is None:
        return refuse(NO_SOURCE)
    if about.span is erp.Span.NONE and heard.read_when(read.left).time is not Time.NONE:
        return clarify(f"{about.label}: o Teseu não separa esta lista por período. Peça sem a data, ou veja no Bling.")
    rules, span, recent = await asked.use.rules(), None, False
    today = asked.now.astimezone(erp_answers.LOCAL).date()
    if about.span is erp.Span.ASKED:
        said = replace(asked, message=read.left)
        late = read.state == "vencidas" and heard.read_when(read.left).time is Time.NONE
        if late and found.periodo is None and not (earlier and earlier.start):
            # Ninguém disse este período: a resposta avisa, e ele não passa para a próxima pergunta.
            span, recent = (today - _YEAR, today - timedelta(days=1)), True
        else:
            dates = await _dates(said, found, rules)
            if isinstance(dates, Outcome):
                return _waiting(dates, waiting)
            span = dates
        if not recent:
            waiting = replace(waiting, start=span[0], end=span[1], rules=rules.number)
    if stocked and read.horizon is None:
        return clarify(planning.QUESTIONS[Waits.HORIZON], replace(waiting, waits=Waits.HORIZON))
    if stocked and not 1 <= read.horizon <= meaning.MAX_HORIZON:
        return clarify(planning.QUESTIONS[Waits.HORIZON])
    needs = about.needs
    if read.topic in erp_answers.WITH_NAMES and erp.holds(access, [Permission.VIEW_CUSTOMERS]):
        needs = tuple(dict.fromkeys((*needs, Permission.VIEW_CUSTOMERS)))

    async def still() -> None:
        """Todas as permissões, antes de cada leitura: a rota confere uma, e a resposta usa várias."""
        if not erp.holds(await asked.use.access(), needs):
            raise AccessDenied()
        if asked.still is not None:
            await asked.still()

    scope = partial(deposit_scope, asked.use.database, asked.who, Permission.VIEW_STOCK, unit=None)
    seen = Witness(asked.use, still)
    question = erp_answers.Question(read, span, needs, rules, asked.now, asked.products, asked.sold, scope, recent)
    try:
        done = await erp_answers.answer(question, seen)
    except NotAvailable as exc:  # nada foi pedido ao Bling
        return refuse(exc.shown)
    warnings = [*done.warnings, *(_changed_rule(asked, found, done.rules) if done.rules else [])]
    source = " e ".join(dict.fromkeys(one.name for one in done.sources)) or "Bling"
    detail = _detail(
        asked, source, (done.stock and done.stock.read_at) or asked.now, done.criteria, waiting, avisos=warnings,
        simulada=any(one.simulated for one in done.sources),
    )  # fmt: skip
    proof = Proof(needs, seen.generation, done.stock and done.stock.scope, rules=done.rules)
    return _looked_up(done.text, detail, proof, done.table)


def _erp_spec(topics: Sequence[Topic]) -> ToolSpec:
    dates = {name: value for name, value in _DATES.items() if name != "unidade"}
    return ToolSpec(
        ERP,
        "Consulta no Bling um destes assuntos da empresa toda. Leva só o assunto e o período: a aplicação lê a "
        "situação e os outros critérios na mensagem. " + _NO_GUESS,
        _schema(
            **dates,
            unidade=_text("O nome da unidade como a pessoa escreveu, ou null."),
            assunto={"type": "string", "enum": [one.value for one in topics], "description": "O assunto."},
        ),
    )


# --- biblioteca ------------------------------------------------------------------------------------


async def _library(asked: Asked, found: _Library) -> Outcome:
    """O trecho como está escrito, com a referência. Ele não volta para o modelo nem fica guardado na conversa."""
    if not asked.knowledge:
        return refuse(technical.OUT_OF_USE)
    if asked.still is not None:
        await asked.still()
    started, before = time.monotonic(), asked.before.lookup
    if before and before.tool == TECHNICAL and technical.asks_source(asked.message, before):
        return await _technical(asked, _Technical(continua=True, assunto=About.FITS))
    sought = library.understood(asked.message, found.texto, before, asked.confirmed)
    if asked.before.lost and technical.asks_source(asked.message):
        return clarify(LOST)
    vector = await shelves.meaning_of(sought.asked, asked.embedder)
    async with company_transaction(asked.use.database, asked.who) as operation:
        session, company = operation.session, asked.who.company_id
        listing = not sought.asked.groups and not sought.asked.codes
        if listing:
            names, count = await shelves.titles(session, company, sought.only)
            shown = names
        else:
            look = partial(shelves.find, session, company, sought.asked, embedder=asked.embedder, vector=vector)
            hits = await look(sought.only)
            other = not hits and sought.only.kind is not None
            if other:  # o tipo que a pessoa disse pode não ser o que quem importou escolheu
                hits = await look(replace(sought.only, kind=None))
            shown = hits
    used = tuple(dict.fromkeys((one.document, one.number) for one in shown))
    logger.info("Biblioteca: %d documentos, %.0f ms.", len(used), (time.monotonic() - started) * 1000)
    lookup = Lookup(LIBRARY, technical=library.kept(sought))
    if not used:
        nothing = clarify(library.nothing(sought), lookup)
        # Só o que tem cara de técnico: uma regra da loja não está na internet.
        outside = sought.asked.codes or sought.only.brand or sought.only.category
        outside = outside and sought.only.kind is not shelves.Kind.PROCEDURE
        return await _or_outside(nothing, asked) if outside else nothing
    asked.reused.extend(sought.reused)
    criteria = [*sought.criteria]
    if listing:
        text = f"A biblioteca da loja tem {count} {'documento' if count == 1 else 'documentos'} para esta pergunta."
        text += " Diga o assunto para eu procurar dentro deles."
        table, warnings = library.titles_table(names, count), []
    else:
        text, table, warnings = library.described(hits), library.table(hits, sought), library.warnings(hits)
        if other:
            warnings.append("Não achei no tipo de documento que você pediu. Estes trechos são de outro tipo.")
        criteria += [(f"Trecho {place}", one.where) for place, one in enumerate(hits, 1)]
        criteria.append(("Confiança", library.CONFIDENCE))
    if technical.asks_if_it_fits(asked.message):
        warnings.append(library.NOT_PROOF)
    owners = frozenset(one.unit for one in shown if one.unit)
    proof = Proof(Permission.USE_CHAT, None, documents=used, owners=owners)
    detail = _detail(asked, "Biblioteca da loja", asked.now, criteria, lookup, avisos=warnings)
    return _looked_up(text, detail, proof, table)


# --- internet -------------------------------------------------------------------------------------


async def _web(asked: Asked, found: _Web) -> Outcome:
    """O modelo só diz que a pergunta pede a internet. O que sai é lido na mensagem, e procurado por `online`."""
    if (why := await _closed(asked)) is not None:
        return refuse(why)
    if not asks(asked.message):  # só foi oferecida se a pessoa pediu
        return clarify("Para eu pesquisar na internet, peça com o assunto na mesma mensagem.")
    search = web.wanted(asked.message, found.continua)
    return clarify(search) if isinstance(search, str) else Outcome(clarify("").whole, search=search)


async def _closed(asked: Asked) -> str | None:
    """Por que esta pessoa não pesquisa na internet, se for o caso."""
    policy = asked.policy or WebPolicy()
    if asked.web is None:
        return web.WITHOUT
    if policy.mode is Mode.OFF:
        return web.OFF
    return None if policy.lets((await asked.use.access()).role) else web.REFUSED[NotNow.ROLE]


async def _or_outside(done: Outcome, asked: Asked) -> Outcome:
    """A casa procurou e não tem a resposta. Se o proprietário deixou, a internet é procurada sem ninguém pedir."""
    if web.automatic(asked.policy, (await asked.use.access()).role):
        return replace(done, search=web.unasked(asked.message))
    return done


async def _also_outside(done: Outcome, asked: Asked) -> Outcome:
    """A pessoa pediu a casa e a internet na mesma frase: uma não toma o lugar da outra."""
    why = await _closed(asked) or web.wanted(asked.message)
    return _adding(done, why) if isinstance(why, str) else replace(done, search=why)


def _adding(done: Outcome, sentence: str) -> Outcome:
    return replace(done, whole=replace(done.whole, body=f"{done.whole.body} {sentence}".strip()))


async def online(outcome: Outcome, asked: Asked) -> Outcome:
    """Faz a pesquisa que uma consulta deixou pendente. O que a consulta já respondeu continua valendo sem ela."""
    search, done = outcome.search, replace(outcome, search=None)
    if search is None or asked.web is None:
        return done
    alone = not done.whole.body
    version = (asked.policy or WebPolicy()).version
    found = await web.look(asked.web, asked.use.database, asked.who, search, version, asked.still)
    if isinstance(found, NotNow):
        return refuse(web.REFUSED[found]) if alone else _adding(done, web.REFUSED[found])
    if found is None:
        # A tela já disse que estava pesquisando, e as palavras podem ter saído: a pessoa fica sabendo das duas coisas.
        return refuse(web.FAILED) if alone else _adding(done, f"Enviei “{search.words}” à busca. {web.FAILED}")
    body = f"{done.whole.body} {web.text(found)}".strip()
    more = web.detail(found, search.stayed)
    detail = web.beside(done.whole.detail or {}, more, asked.now.isoformat())
    proof = replace(done.whole.proof or Proof(Permission.USE_CHAT, None), web=version)
    return replace(_looked_up(body, detail, proof, done.table), pages=web.table(found))


async def _missing(_: Asked, found: _Missing) -> Outcome:
    return clarify(_ASK[found.falta])


async def _guide(asked: Asked, found: _Guide) -> Outcome:
    text = guidance.TEXTS[found.tema]
    if asked.knowledge and found.tema in guidance.WITH_THE_BASE:
        text = guidance.WITH_THE_BASE[found.tema]
    if subject(asked.message, asked.before) is Subject.STORE:  # a orientação não responde o que foi perguntado
        text = f"{NOT_LOOKED} {text}"
    return Outcome(Whole(Kind.GENERAL, text, {"orientacao": found.tema.value, "origem": guidance.OURS.shown()}))


REGISTRY: Mapping[str, Tool] = {
    tool.spec.name: tool
    for tool in (
        Tool(
            ToolSpec(
                ORDERS,
                "Lista os pedidos de venda da empresa toda em um período. Só consulta: não cria nem altera nada, não "
                "calcula totais e não filtra por cliente nem vendedor. " + _NO_GUESS,
                _schema(
                    **_DATES,
                    grupo=_choice(
                        [*(one.value for one in StatusGroup), "todas"],
                        "incluidas: contam como venda. abertas: ainda em aberto. canceladas: desfeitas. todas: sem "
                        "separar. null: a pessoa não falou de situação.",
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
                "use para uma situação, um cliente ou um produto, nem para valor faturado ou recebido. " + _NO_GUESS,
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
                    **_CONTINUES,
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
                _schema(falta={"type": "string", "enum": list(get_args(MissingPart)), "description": "O que falta."}),
            ),
            _Missing,
            Permission.USE_CHAT,
            _missing,
        ),
        Tool(
            ToolSpec(
                GUIDE,
                "Responde com uma orientação geral já escrita, sem consultar a loja. Use em cumprimentos e em dúvidas "
                "gerais sobre peças e consertos. Temas: "
                + "; ".join(f"{topic.value}, para {when}" for topic, when in guidance.WHEN.items())
                + ".",
                _schema(
                    tema={"type": "string", "enum": [one.value for one in guidance.Topic], "description": "O tema."}
                ),
            ),
            _Guide,
            Permission.USE_CHAT,
            _guide,
        ),
        Tool(
            ToolSpec(
                TECHNICAL,
                "Consulta a base técnica: se uma peça serve em um aparelho, que peça substitui outra, os dados de uma "
                "peça ou de um modelo, o que muda com a tensão e o que um código de erro quer dizer. Para o estoque "
                "das peças que servem, use só esta: a aplicação o acrescenta. Copie os códigos como a pessoa os "
                "escreveu.",
                _schema(
                    continua={"type": "boolean", "description": "true se a mensagem completa a consulta anterior."},
                    assunto={"type": "string", "enum": [one.value for one in About], "description": "O assunto."},
                    codigo=_text("O código da peça, ou null."),
                    outro_codigo=_text("O código da segunda peça, em uma equivalência, ou null."),
                    modelo=_text("O modelo do aparelho, ou null."),
                    marca=_text("A marca, ou null."),
                    etiqueta=_text("O PNC ou o SKU da etiqueta do aparelho, ou null."),
                    erro=_text("O código do painel, ou null."),
                    descricao=_text("O nome da peça, se não houver código, ou null."),
                ),
            ),
            _Technical,
            Permission.USE_CHAT,
            _technical,
        ),
        Tool(
            ToolSpec(
                LIBRARY,
                "Procura nos manuais, procedimentos internos e outros documentos da loja, e mostra o trecho com a "
                "página. Não diz se uma peça serve.",
                _schema(
                    continua={"type": "boolean", "description": "true se a mensagem depende da anterior."},
                    texto=_text("O assunto, com as palavras da pessoa, ou null para listar os documentos."),
                ),
            ),
            _Library,
            Permission.USE_CHAT,
            _library,
        ),
        Tool(
            ToolSpec(
                WEB,
                "Procura em páginas públicas da internet. Leva só a escolha: quem tira da mensagem as palavras que "
                "saem é a aplicação.",
                _schema(
                    continua={"type": "boolean", "description": "true se a mensagem depende da anterior."},
                ),
            ),
            _Web,
            Permission.USE_CHAT,
            _web,
        ),
        # O esquema muda com a pessoa: quem o monta é `offered`. Cada operação confere a própria permissão.
        Tool(ToolSpec(ANALYSIS, "", {}), _Analysis, Permission.USE_CHAT, _analysis),
        Tool(_erp_spec(tuple(Topic)), _Erp, Permission.USE_CHAT, _erp),
    )
}


def offered(
    access: Access,
    products: ProductSource | None,
    sold: SoldSource | None = None,
    knowledge: bool = False,
    others: bool = False,
    internet: bool = False,
) -> tuple[ToolSpec, ...]:
    """Só o que o perfil permite e a instalação sabe fazer. O modelo não fica sabendo do resto."""
    found = tuple(
        tool.spec
        for name, tool in REGISTRY.items()
        if refusal(access, tool.needs) is None
        and not (name == PRODUCT and products is None)
        and not (name in (TECHNICAL, LIBRARY) and not knowledge)
        and not (name == WEB and not internet)
        and name not in (ANALYSIS, ERP)
    )
    more = [_analysis_spec(access, products, sold)]
    if others and (topics := erp.allowed(access)):
        more.append(_erp_spec(topics))
    return (*found, *(one for one in more if one))


def narrowed(allowed: tuple[ToolSpec, ...], message: str, earlier: Before) -> tuple[ToolSpec, ...]:
    """Das permitidas, só as que a aplicação aceitaria para esta mensagem. Cada uma custa texto em toda pergunta.

    Não é um palpite sobre a intenção: é a mesma leitura que depois recusaria a proposta. Na dúvida, vão todas.
    A internet é a exceção: ela só vai se a pessoa a pediu, e então vai sozinha. Quando a base e a biblioteca não têm a
    resposta, quem a procura é a aplicação.
    """
    names = {one.name for one in allowed}
    if WEB in names:
        house = asks_both(message) and names & {TECHNICAL, LIBRARY}
        if asks(message) and not house:  # também desligada: a resposta diz quem a liga
            return tuple(one for one in allowed if one.name == WEB)
        allowed = tuple(one for one in allowed if one.name != WEB)
    if ERP in names:
        was = earlier.lookup is not None and earlier.lookup.tool == ERP
        before = Topic(dict(earlier.lookup.erp)["assunto"]) if was else None
        read = erp.read(message, before)
        offered_topics = next(one for one in allowed if one.name == ERP).parameters["properties"]["assunto"]["enum"]
        allowed = tuple(one for one in allowed if one.name != ERP)
        # Só o assunto lido vai no esquema: um catálogo inteiro custaria texto em toda pergunta.
        if read.topic is not None and read.topic in offered_topics:
            spec = _erp_spec([read.topic])
            said_now = erp.read(message)
            if said_now.clear:
                # Sem `pedir_informacao`: o que falta, a própria consulta pergunta, e guarda o assunto. O que só a REST
                # lê pode estar em um documento da loja.
                also = (GUIDE, LIBRARY) if erp_answers.only_rest(read.topic) else (GUIDE,)
                return (*(one for one in allowed if one.name in also), spec)
            if _not_of_sales(message, earlier):
                allowed = tuple(one for one in allowed if one.name not in (ORDERS, TOTAL))
            allowed = (*allowed, spec)
    if LIBRARY in names:
        was = earlier.lookup is not None and earlier.lookup.tool == LIBRARY
        if library.asks(message) and not technical.beyond(message):
            return tuple(one for one in allowed if one.name not in (ORDERS, TOTAL, ANALYSIS, PRODUCT))
        # Uma pergunta que não é sobre os dados da loja pode ter a resposta em um documento, mesmo sem dizer “manual”. E
        # começar com “a” ou “o” depois de uma consulta não a torna uma continuação.
        if not was and not library.may_ask(message) and subject(message, Before()) is not Subject.GENERAL:
            allowed = tuple(one for one in allowed if one.name != LIBRARY)
    if TECHNICAL in names:
        was = earlier.lookup is not None and earlier.lookup.tool == TECHNICAL
        both = technical.wants_stock(message)  # a base aponta as peças, e a aplicação junta o estoque delas
        if technical.asks(message) and (both or not technical.beyond(message)):
            return tuple(one for one in allowed if one.name not in (ORDERS, TOTAL, ANALYSIS))
        if not was and not technical.may_ask(message) and technical.beyond(message):
            allowed = tuple(one for one in allowed if one.name != TECHNICAL)
    if ANALYSIS not in names:
        return allowed
    if earlier.lost or (earlier.lookup and earlier.lookup.tool == ANALYSIS):
        return allowed
    if meaning.is_an_analysis(message):
        return tuple(one for one in allowed if one.name not in (ORDERS, TOTAL, PRODUCT))
    read = meaning.read(message)
    if read.refers or len(read.codes) > 1:
        return allowed
    return tuple(one for one in allowed if one.name != ANALYSIS)


async def run(name: str, arguments: dict[str, Any], asked: Asked) -> Outcome:
    """Confere a proposta e consulta. O nome já foi conferido com o que foi oferecido."""
    tool = REGISTRY[name]
    if reason := refusal(await asked.use.access(), tool.needs):  # o perfil pode ter mudado enquanto o modelo escrevia
        return refuse(reason)
    try:
        found = tool.arguments.model_validate(arguments)
    except ValidationError as exc:
        if "unidade" in {error["loc"][0] for error in exc.errors() if error["loc"]}:
            return clarify(_ASK["unidade"])
        fields = {error["loc"][0] for error in exc.errors() if error["loc"]}
        if fields & {"data_inicial", "data_final", "periodo", "base_inicial", "base_final", "base_periodo"}:
            return clarify("Não entendi o período. " + _ASK["periodo"])
        if fields & {"pagina", "limite"}:
            return clarify(f"Posso trazer de 1 a {MAX_LIMIT} pedidos por página, a partir da página 1.")
        if "tema" in fields:
            return clarify(guidance.ELSE)
        return clarify("Não entendi o que consultar. Reescreva a pergunta com o período, o produto ou a situação.")
    if isinstance(found, _Continues) and found.continua and asked.before.lost:
        return clarify(LOST)
    try:
        done = await tool.run(asked, found)
        return await _also_outside(done, asked) if name in (TECHNICAL, LIBRARY) and asks_both(asked.message) else done
    except QueryFailed as exc:
        if exc.kind in (Failure.INVALID, Failure.RECONNECT):
            return refuse(exc.shown)
        raise
