"""O que o modelo pode propor e o que a aplicação faz com a proposta. A lista é fechada, e tudo aqui é leitura.

O modelo escolhe uma consulta e os argumentos. Daqui para a frente ele não participa: quem confere, consulta, soma e
escreve a resposta é a aplicação, e nenhum registro do Bling volta para o modelo.
"""

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from functools import partial
from typing import Annotated, Any, Literal, Protocol, get_args

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from app.access.capabilities import UNIT_NOT_SEPARATED, refusal
from app.access.context import Identity
from app.access.links import deposit_scope
from app.access.permissions import Access, Permission
from app.assistant import guidance, heard
from app.assistant.context import Before, Lookup, Place, pick, places, which
from app.assistant.contracts import ToolSpec
from app.assistant.conversations import Kind, Whole
from app.assistant.heard import Status, Time
from app.assistant.phrases import brl, describe_page, describe_total, period
from app.assistant.proof import Proof, Witness
from app.assistant.speech import NOT_LOOKED, Subject, subject
from app.bling_mcp import BlingReading
from app.business_rules.policy import Relative
from app.business_rules.versions import RulesVersion
from app.database.engine import Database
from app.products.service import NO_SOURCE, Found, ProductsResponse, StockState, find_products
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
GUIDE = "orientar"
SHOWN_ORDERS = 20
SHOWN_PRODUCTS = 10


class Use(Company, Protocol):
    """`CompanyUse`, em app/routers/guard.py, com o que as consultas de produto também precisam."""

    database: Database

    async def access(self) -> Access: ...

    async def rules(self) -> RulesVersion: ...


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
    before: Before = Before()
    codes: tuple[str, ...] = ()  # conferidos pela pessoa em um arquivo: valem como se ela os tivesse escrito
    confirmed: tuple[str, ...] = ()  # os outros valores conferidos por ela, para uma descrição
    still: Callable[[], Awaitable[None]] | None = None  # se o assistente e o modelo continuam aprovados
    reused: list[str] = field(default_factory=list)  # o que veio da pergunta anterior, para dizer na resposta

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
            return clarify(which(known), waiting) if waiting.tool == PRODUCT else refuse(UNIT_NOT_SEPARATED)
        if previous is None:
            return None
        if same := next((one for one in known if one.id == previous), None):
            asked.reused.append("unidade")
            return same
        return clarify("A unidade da pergunta anterior não está mais entre as suas. Diga qual unidade.", waiting)
    chosen = pick(known, found.unidade, asked.message, previous)
    return clarify(chosen, waiting) if isinstance(chosen, str) else chosen


async def _dates(asked: Asked, found: _Period) -> tuple[date, date] | Outcome:
    """As datas que a pessoa disse, as da consulta que ela continua ou as que a empresa definiu para um nome.

    A aplicação lê a mensagem por conta própria. O que o modelo propôs só vale se for igual ao que ela leu.
    """
    earlier = asked.earlier(found)
    known = (earlier.start, earlier.end) if earlier and earlier.start and earlier.end else None
    said, proposed = heard.read_when(asked.message, known), (found.data_inicial, found.data_final)
    if found.periodo is not None:
        if any(proposed) or said.named is not found.periodo:
            return clarify(_ASK["periodo"])
        named = await periods_of(asked.use, asked.now)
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


async def _orders(asked: Asked, found: _Orders) -> Outcome:
    earlier = asked.earlier(found)
    if not (earlier and earlier.tool in (ORDERS, TOTAL)) and not heard.asks_for_orders(asked.message):
        return clarify(_ASK["consulta"])
    group = _group(asked, found, earlier)
    if isinstance(group, Outcome):
        return _waiting(group, Lookup(ORDERS, earlier and earlier.start, earlier and earlier.end))
    for name, agrees in (
        ("pagina", heard.page_agrees(asked.message, found.pagina)),
        ("limite", heard.limit_agrees(asked.message, found.limite)),
    ):
        if not agrees:
            return clarify(_ASK[name])
    waiting = Lookup(ORDERS, earlier and earlier.start, earlier and earlier.end, group)
    place = await _place(asked, found, Permission.VIEW_ORDERS, waiting)
    if isinstance(place, Outcome):
        return place
    if place:
        return refuse(UNIT_NOT_SEPARATED)
    dates = await _dates(asked, found)
    if isinstance(dates, Outcome):
        return _waiting(dates, Lookup(ORDERS, group=group))
    rules: RulesVersion | None = await asked.use.rules() if group else None
    seen = Witness(asked.use, asked.still)
    page = await orders_of(seen, *dates, found.pagina or 1, found.limite or SHOWN_ORDERS, grupo=group)
    criteria = [("Período", period(*dates)), ("Data", "Data do pedido"), ("Lojas", "Todas as lojas somadas")]
    if group:
        criteria.append(("Situações", _GROUPS[group]))
    lookup = Lookup(ORDERS, *dates, group=group, rules=rules.number if rules else None)
    warnings = [*([page.aviso] if page.aviso else []), *(_changed_rule(asked, found, rules.number) if rules else [])]
    detail = _detail(asked, "Bling", asked.now, criteria, lookup, avisos=warnings)
    text = describe_page(page)
    if group:
        text = f"{_GROUPS[group]}: {text[0].lower()}{text[1:]}"
    return _looked_up(text, detail, Proof(Permission.VIEW_ORDERS, seen.generation), _orders_table(page))


async def _total(asked: Asked, found: _Total) -> Outcome:
    earlier = asked.earlier(found)
    if not (earlier and earlier.tool == TOTAL) and not heard.asks_for_a_total(asked.message):
        return clarify(_ASK["consulta"])
    if heard.read_status(asked.message) not in (Status.NONE, Status.ALL, StatusGroup.COUNTED):
        return clarify(ONE_STATUS)
    waiting = Lookup(TOTAL, earlier and earlier.start, earlier and earlier.end)
    place = await _place(asked, found, Permission.VIEW_REVENUE, waiting)
    if isinstance(place, Outcome):
        return place
    if place:
        return refuse(UNIT_NOT_SEPARATED)
    dates = await _dates(asked, found)
    if isinstance(dates, Outcome):
        return _waiting(dates, Lookup(TOTAL))
    seen = Witness(asked.use, asked.still)
    total: SalesTotalResponse = await total_of(seen, *dates)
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


async def _which_product(asked: Asked, found: _Product) -> tuple[SearchBy, str] | Outcome:
    """O código ou a descrição que a pessoa escreveu, agora ou na consulta que ela continua."""
    earlier = asked.earlier(found)
    if found.codigo is None and found.descricao is None and earlier and earlier.by and earlier.text:
        known = await places(asked.use.database, asked.who, Permission.VIEW_STOCK)
        names = [found.unidade or "", *(one.name for one in known)]
        if not heard.only_the_same_product(asked.message, earlier.text, names):
            return clarify(_ASK["produto"])  # a mensagem fala de outra coisa, e o modelo não a levou
        if earlier.generation is not None:
            now = await deposit_scope(asked.use.database, asked.who, Permission.VIEW_STOCK)
            if now.generation != earlier.generation:  # em outra conta, o mesmo código pode ser outra peça
                return clarify("A conta do Bling mudou desde a pergunta anterior. " + _ASK["produto"])
        asked.reused.append("produto")
        return earlier.by, earlier.text
    if (found.codigo is None) == (found.descricao is None):
        return clarify(_ASK["produto"])
    if found.codigo:
        said = found.codigo in asked.codes or heard.code_was_said(found.codigo, asked.message)
        return (SearchBy.CODE, found.codigo) if said else clarify(_ASK["produto"])
    same = earlier and earlier.by is SearchBy.DESCRIPTION and earlier.text == found.descricao
    if same and heard.only_the_same_product(asked.message, earlier.text):
        asked.reused.append("produto")
    elif not heard.description_was_said(found.descricao, asked.message, asked.confirmed):
        return clarify(_ASK["produto"])
    return SearchBy.DESCRIPTION, found.descricao


async def _product(asked: Asked, found: _Product) -> Outcome:
    if asked.products is None:
        return refuse(NO_SOURCE)
    chosen = await _which_product(asked, found)
    if isinstance(chosen, Outcome):
        return chosen
    by, text = chosen
    place = await _place(asked, found, Permission.VIEW_STOCK, Lookup(PRODUCT, by=by, text=text))
    if isinstance(place, Outcome):
        return place
    source, unit = asked.products, place.id if place else None
    scope = partial(deposit_scope, asked.use.database, asked.who, Permission.VIEW_STOCK, unit=unit)

    async def search(bling: BlingReading) -> Found:
        return await find_products(bling, source, scope, by, text, 1, SHOWN_PRODUCTS, unit)

    seen = Witness(asked.use, asked.still)
    found_now = await seen.run(Permission.VIEW_STOCK, search)
    result = found_now.response
    criteria = [("Código" if by is SearchBy.CODE else "Descrição", text), ("Depósitos", result.escopo)]
    warnings = [*result.avisos, *(["Os saldos têm mais de 15 minutos."] if result.defasado else [])]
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


async def _missing(_: Asked, found: _Missing) -> Outcome:
    return clarify(_ASK[found.falta])


async def _guide(asked: Asked, found: _Guide) -> Outcome:
    text = guidance.TEXTS[found.tema]
    if subject(asked.message, asked.before) is Subject.STORE:  # a orientação não responde o que foi perguntado
        text = f"{NOT_LOOKED} {text}"
    return Outcome(Whole(Kind.GENERAL, text, {"orientacao": found.tema.value}))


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
        if "unidade" in {error["loc"][0] for error in exc.errors() if error["loc"]}:
            return clarify(_ASK["unidade"])
        fields = {error["loc"][0] for error in exc.errors() if error["loc"]}
        if fields & {"data_inicial", "data_final", "periodo"}:
            return clarify("Não entendi o período. " + _ASK["periodo"])
        if fields & {"pagina", "limite"}:
            return clarify(f"Posso trazer de 1 a {MAX_LIMIT} pedidos por página, a partir da página 1.")
        if "tema" in fields:
            return clarify(guidance.ELSE)
        return clarify("Não entendi o que consultar. Reescreva a pergunta com o período, o produto ou a situação.")
    if isinstance(found, _Continues) and found.continua and asked.before.lost:
        return clarify(LOST)
    try:
        return await tool.run(asked, found)
    except QueryFailed as exc:
        if exc.kind in (Failure.INVALID, Failure.RECONNECT):
            return refuse(exc.shown)
        raise
