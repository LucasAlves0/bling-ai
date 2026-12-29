"""As consultas de vendas, para quem precisar delas: as rotas, o chat e o que vier depois.

Nada aqui conhece HTTP. Uma consulta que não pôde ser feita vira `QueryFailed`, com uma frase para a pessoa e sem
nenhum texto do Bling; quem responde escolhe o que fazer com ela (app/routers/failures.py).
"""

import logging
import math
import re
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Annotated, Any, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, Field

from app.access.permissions import AccessDenied, Permission
from app.bling_failures import describe_failure
from app.bling_mcp import BlingReader
from app.business_rules.policy import (
    Policy,
    Problem,
    Relative,
    StatusProblem,
    StatusRef,
    defined_periods,
    relative_period,
    resolve,
)
from app.business_rules.versions import RulesVersion
from app.database.errors import DatabaseError
from app.mcp_auth import AuthorizationInProgress, AuthorizationRequired
from app.sales_orders import (
    SalesModuleNotFound,
    SalesStatusCatalog,
    get_sales_order,
    list_sales_orders,
    list_sales_statuses,
)
from app.sales_totals import InvalidOrder, OrderChanged, TotalAccumulator
from app.tool_response import ResourceNotFound, ToolCallFailed, UnexpectedToolResponse

logger = logging.getLogger("uvicorn.error")

DEFAULT_LIMIT = 100
MAX_LIMIT = 100
# Trava contra uma paginação que não termina: 20 mil pedidos em um período.
MAX_TOTAL_PAGES = 200


class Failure(StrEnum):
    INVALID = "invalid"  # quem perguntou precisa mudar a pergunta
    RECONNECT = "reconnect"  # falta a autorização do Bling
    MISSING = "missing"
    BLING = "bling"  # o Bling recusou, ou respondeu de um jeito desconhecido
    TIMEOUT = "timeout"
    UNAVAILABLE = "unavailable"  # agora não, por limite ou por uma falha daqui


class QueryFailed(Exception):
    def __init__(self, kind: Failure, shown: str, retry_after: int | None = None) -> None:
        self.kind = kind
        self.shown = shown
        self.retry_after = retry_after
        super().__init__(shown)


_WHY = {Problem.MISSING: "não foi encontrada na conta", Problem.AMBIGUOUS: "aparece mais de uma vez na conta"}


def does_not_apply(problem: StatusProblem, consequence: str) -> QueryFailed:
    logger.error("A regra da empresa não se aplica à conta.")
    return QueryFailed(Failure.BLING, f"A situação “{problem.nome}” {_WHY[problem.problema]}, e {consequence}.")


def only_valid_period(start: date, end: date) -> None:
    if start > end:
        raise QueryFailed(Failure.INVALID, "data_inicial não pode ser posterior a data_final.")


_KINDS = {"timeout": Failure.TIMEOUT, "storage": Failure.UNAVAILABLE, "limited": Failure.UNAVAILABLE}


@contextmanager
def bling_errors(operation: str) -> Iterator[None]:
    """Traduz falhas da consulta em `QueryFailed` e em logs com mensagens controladas."""
    try:
        yield
    except (AccessDenied, DatabaseError, QueryFailed):  # cada uma já tem a própria resposta
        raise
    except (AuthorizationRequired, AuthorizationInProgress) as exc:
        raise QueryFailed(Failure.RECONNECT, str(exc)) from None
    except ResourceNotFound:
        raise QueryFailed(Failure.MISSING, "Registro não encontrado no Bling.") from None
    except ToolCallFailed:
        logger.error("%s: a ferramenta do Bling retornou erro.", operation)
        raise QueryFailed(Failure.BLING, "O Bling não conseguiu executar a consulta.") from None
    except SalesModuleNotFound:
        logger.error("%s: módulo de pedidos de venda não identificado.", operation)
        raise QueryFailed(
            Failure.BLING, "Não foi possível identificar o módulo de pedidos de venda no Bling."
        ) from None
    except UnexpectedToolResponse as exc:
        logger.error("%s: formato de resposta inesperado (%s).", operation, exc.shape)
        raise QueryFailed(
            Failure.BLING, "O Bling respondeu de um jeito que a aplicação não reconhece. Avise quem cuida do sistema."
        ) from None
    except Exception as exc:
        failure = describe_failure(exc)
        logger.error("%s falhou na etapa %s: %s", operation, failure.stage, failure.message)
        pause = getattr(exc, "seconds", None)
        raise QueryFailed(
            _KINDS.get(failure.stage, Failure.BLING), failure.shown, math.ceil(pause) if pause else None
        ) from None


def _parse_iso_date(value: Any) -> date:
    # O tipo date do Pydantic também aceita timestamps; aqui só vale YYYY-MM-DD.
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("use o formato YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError("data inexistente no calendário") from None


IsoDate = Annotated[date, BeforeValidator(_parse_iso_date)]


class SalesOrdersResponse(BaseModel):
    data_inicial: date
    data_final: date
    situacoes: list[int] = Field([], description="Só pedidos nestas situações; vazio se não houve filtro.")
    pagina: int
    limite: int
    quantidade: int = Field(description="Pedidos nesta página, não o total do período.")
    tem_mais: bool | None = Field(description="Indicador has_more do Bling; null se ele não informar.")
    proxima_pagina: int | None = Field(
        description="Valor de `pagina` para a próxima chamada, com os mesmos filtros; null se não houver."
    )
    aviso: str | None = Field(None, description="Por que a lista pode não estar inteira, se o Bling se contradisse.")
    pedidos: list[dict[str, Any]]


EMPTY_WITH_MORE = "O Bling indicou que há mais pedidos, mas esta página veio vazia. A lista pode estar incompleta."


def _status_of(order: dict[str, Any]) -> Any:
    status = order.get("situacao")
    return status.get("id") if isinstance(status, dict) else None


async def fetch_orders_page(
    bling: BlingReader,
    data_inicial: date,
    data_final: date,
    pagina: int,
    limite: int,
    situacoes: Sequence[int] = (),
) -> SalesOrdersResponse:
    """Consulta uma página com parâmetros já validados."""
    with bling_errors("Consulta de pedidos"):
        try:
            page = await list_sales_orders(bling, data_inicial, data_final, pagina, limite, situacoes)
        except Exception as exc:
            if not situacoes or describe_failure(exc).stage != "contract":
                raise
            logger.error("Consulta de pedidos: o contrato não aceita o filtro por situação.")
            raise QueryFailed(
                Failure.BLING, "O Bling não aceita mais este filtro por situação. Consulte o período sem ele."
            ) from None
    if situacoes and any(_status_of(order) not in situacoes for order in page.orders):
        # Esconder os que vieram a mais daria uma lista que parece certa e não é: os outros podem ter ficado de fora.
        logger.error("Consulta de pedidos: o filtro por situação não foi respeitado.")
        raise QueryFailed(Failure.BLING, "O Bling não respeitou o filtro por situação. Consulte o período sem ele.")

    # Sem o indicador do Bling, uma página com pedidos ainda pode ter continuação.
    may_continue = bool(page.orders) and page.has_more is not False
    return SalesOrdersResponse(
        data_inicial=data_inicial,
        data_final=data_final,
        situacoes=list(situacoes),
        pagina=pagina,
        limite=limite,
        quantidade=len(page.orders),
        tem_mais=page.has_more,
        proxima_pagina=pagina + 1 if may_continue else None,
        aviso=EMPTY_WITH_MORE if page.has_more and not page.orders else None,
        pedidos=page.orders,
    )


class StatusGroup(StrEnum):
    """Um grupo de situações definido nas regras da empresa."""

    COUNTED = "incluidas"
    OPEN = "abertas"
    CANCELLED = "canceladas"


async def fetch_statuses(bling: BlingReader) -> SalesStatusCatalog:
    with bling_errors("Consulta de situações"):
        return await list_sales_statuses(bling)


async def fetch_order(bling: BlingReader, id_pedido: int) -> dict[str, Any]:
    with bling_errors("Detalhe do pedido"):
        return await get_sales_order(bling, id_pedido)


_UNDEFINED = {
    StatusGroup.COUNTED: "vendas",
    StatusGroup.OPEN: "pedidos em aberto",
    StatusGroup.CANCELLED: "vendas canceladas",
}


def _statuses_of(group: StatusGroup, policy: Policy, catalog: SalesStatusCatalog) -> list[int]:
    wanted: tuple[StatusRef, ...] = getattr(policy, group.value)
    only = resolve(
        policy.model_copy(update={"incluidas": wanted, "excluidas": (), "canceladas": (), "abertas": ()}),
        catalog.statuses,
    )
    for problem in only.blocking:
        raise does_not_apply(problem, "este grupo depende dela")
    return sorted(only.included)


class TotalCriteria(BaseModel):
    situacoes: list[str]
    data: str = "Data do pedido"
    valor: str = "Campo total do pedido no Bling"
    lojas: str = "Todas as lojas somadas"


class RuleRef(BaseModel):
    """A versão que produziu o total."""

    versao: int = Field(description="0 é a regra inicial do Teseu, até a empresa publicar a própria.")
    publicada_em: datetime | None
    substituida: bool = Field(False, description="Outra versão foi publicada durante o cálculo.")


class SalesTotalResponse(BaseModel):
    data_inicial: date
    data_final: date
    completo: bool = Field(description="false se alguma página não pôde ser somada; os números são parciais.")
    motivo_incompleto: str | None = None
    precisa_reconectar: bool = False
    quantidade: int = Field(description="Pedidos que atendem aos critérios.")
    valor: Decimal = Field(description="Soma em reais, enviada como texto para não perder precisão.")
    ticket_medio: Decimal | None = Field(
        description="Valor dividido pela quantidade. null sem pedidos ou com o cálculo incompleto."
    )
    moeda: Literal["BRL"] = "BRL"
    pedidos_consultados: int = Field(description="Pedidos lidos no período, em qualquer situação.")
    paginas_consultadas: int = Field(description="Quantas páginas entraram na soma.")
    situacoes_desconhecidas: int = Field(
        description="Pedidos lidos em uma situação que a conta não lista. Ficam fora do total."
    )
    escopo: Literal["empresa"] = Field("empresa", description="O Bling não separa os pedidos por unidade.")
    origem: Literal["bling"] = "bling"
    calculado_em: datetime
    criterios: TotalCriteria
    regra: RuleRef | None = Field(description="null só na simulação de um rascunho.")


def average(total: TotalAccumulator) -> Decimal | None:
    return (total.amount / total.count).quantize(Decimal("0.01"), ROUND_HALF_UP) if total.count else None


def criteria_of(policy: Policy) -> TotalCriteria:
    return TotalCriteria(situacoes=[status.nome for status in policy.incluidas])


async def compute_totals(
    bling: BlingReader, data_inicial: date, data_final: date, rules: Sequence[RulesVersion], catalog: SalesStatusCatalog
) -> list[SalesTotalResponse]:
    """Percorre uma vez as páginas de um período já validado e aplica cada regra aos mesmos pedidos.

    Uma falha antes de somar a primeira página é um erro comum da consulta. Depois dela, o
    resultado parcial é devolvido com `completo` falso.
    """
    known = frozenset(status["id"] for status in catalog.statuses)
    accumulators = []
    for version in rules:
        found = resolve(version.policy, catalog.statuses)
        for problem in found.blocking:
            raise does_not_apply(problem, "o total depende dela")
        accumulators.append(TotalAccumulator(data_inicial, data_final, found.included, known))
    pages = 0

    def result(reason: str | None = None, reconnect: bool = False) -> list[SalesTotalResponse]:
        if reason is not None:
            logger.warning("Total do período incompleto: %s", reason)
        return [
            SalesTotalResponse(
                data_inicial=data_inicial,
                data_final=data_final,
                completo=reason is None,
                motivo_incompleto=reason,
                precisa_reconectar=reconnect,
                quantidade=accumulator.count,
                valor=accumulator.amount,
                ticket_medio=average(accumulator) if reason is None else None,
                pedidos_consultados=accumulator.orders_read,
                paginas_consultadas=pages,
                situacoes_desconhecidas=accumulator.unknown,
                calculado_em=datetime.now(UTC),
                criterios=criteria_of(version.policy),
                regra=RuleRef(versao=version.number, publicada_em=version.published_at),
            )
            for version, accumulator in zip(rules, accumulators, strict=True)
        ]

    for number in range(1, MAX_TOTAL_PAGES + 1):
        try:
            page = await fetch_orders_page(bling, data_inicial, data_final, number, MAX_LIMIT)
        except QueryFailed as exc:
            if number == 1:
                raise
            if exc.kind is Failure.RECONNECT:
                return result(f"A autorização do Bling foi perdida na página {number}.", reconnect=True)
            return result(f"A página {number} falhou. {exc.shown}")
        try:
            new_orders = max([accumulator.add_page(page.pedidos) for accumulator in accumulators])
            pages = number
        except OrderChanged:
            return result("Um pedido mudou no Bling enquanto a soma era feita.")
        except InvalidOrder:
            return result(f"A página {number} tem um pedido sem os dados necessários para o cálculo.")
        if page.proxima_pagina is None and page.aviso is None:
            return result()
        if new_orders == 0:
            return result(f"O Bling indicou continuação, mas a página {number} não trouxe pedidos novos.")
    return result(f"O período passa do limite de {MAX_TOTAL_PAGES} páginas. Escolha um intervalo menor.")


class Company(Protocol):
    """A empresa da sessão, com as conferências de quem pergunta. É `CompanyUse`, em app/routers/guard.py."""

    async def require(self, permission: Permission) -> None: ...
    async def rules(self) -> RulesVersion: ...
    async def run[T](
        self, permission: Permission, action: Callable[[BlingReader], Awaitable[T]], *, unit: UUID | None = None
    ) -> T: ...


async def orders_of(
    use: Company,
    data_inicial: date,
    data_final: date,
    pagina: int = 1,
    limite: int = DEFAULT_LIMIT,
    situacoes: Sequence[int] = (),
    grupo: StatusGroup | None = None,
    unit: UUID | None = None,
    planned: RulesVersion | None = None,
) -> SalesOrdersResponse:
    """Uma página de pedidos. O grupo vira os IDs dele, que a resposta devolve: as próximas páginas usam os mesmos.

    `planned` é a versão que deu as datas e que a resposta cita. O grupo é o dela, ou nada é lido.
    """
    only_valid_period(data_inicial, data_final)
    if situacoes and grupo:
        raise QueryFailed(Failure.INVALID, "Escolha as situações ou um grupo, e não os dois.")
    rules = await use.rules() if grupo else None
    if rules and planned is not None and planned.id != rules.id:
        raise QueryFailed(Failure.UNAVAILABLE, RULE_CHANGED)
    policy = rules.policy if rules else None
    if grupo and not getattr(policy, grupo.value):
        raise QueryFailed(Failure.INVALID, f"A empresa ainda não definiu quais situações são {_UNDEFINED[grupo]}.")

    async def read(bling: BlingReader) -> SalesOrdersResponse:
        wanted = _statuses_of(grupo, policy, await fetch_statuses(bling)) if grupo else situacoes
        return await fetch_orders_page(bling, data_inicial, data_final, pagina, limite, wanted)

    return await use.run(Permission.VIEW_ORDERS, read, unit=unit)


RULE_CHANGED = "A regra da empresa mudou durante a consulta. Faça a pergunta de novo."


async def total_of(
    use: Company,
    data_inicial: date,
    data_final: date,
    unit: UUID | None = None,
    planned: RulesVersion | None = None,
) -> SalesTotalResponse:
    """O total pela regra em vigor quando a consulta começou. Usado também pelo chat.

    `planned` é a versão que deu as datas. Se ela já não for a que vale, nada é somado.
    """
    only_valid_period(data_inicial, data_final)
    await use.require(Permission.VIEW_REVENUE)
    rules = await use.rules()
    if planned is not None and planned.id != rules.id:
        raise QueryFailed(Failure.UNAVAILABLE, RULE_CHANGED)

    async def compute(bling: BlingReader) -> SalesTotalResponse:
        catalog = await fetch_statuses(bling)
        return (await compute_totals(bling, data_inicial, data_final, [rules], catalog))[0]

    total = await use.run(Permission.VIEW_REVENUE, compute, unit=unit)
    total.regra.substituida = (await use.rules()).id != rules.id
    return total


class ComparisonResponse(BaseModel):
    atual: SalesTotalResponse
    base: SalesTotalResponse = Field(description="O período com que se compara, escolhido por quem perguntou.")
    diferenca_valor: Decimal | None = Field(description="Atual menos base, em reais; null se um deles está incompleto.")
    diferenca_quantidade: int | None
    variacao_percentual: Decimal | None = Field(description="Sobre o valor da base; null se ela não permitir a conta.")
    motivo: str | None = Field(description="Por que falta a diferença ou o percentual.")
    aviso: str | None = Field(description="Se os períodos não têm a mesma duração ou têm dias em comum.")


def compare(current: SalesTotalResponse, base: SalesTotalResponse) -> ComparisonResponse:
    complete = current.completo and base.completo
    difference = current.valor - base.valor
    percent = reason = None
    if not complete:
        reason = "Um dos períodos não foi somado por inteiro. Sem os dois, a diferença seria um palpite."
    elif base.valor == 0:
        reason = "O período de comparação somou zero: não existe percentual sobre zero."
    elif base.valor < 0:
        reason = "O período de comparação somou um valor negativo, e o percentual não faria sentido."
    else:
        percent = (difference / base.valor * 100).quantize(Decimal("0.1"), ROUND_HALF_UP)

    def days(total: SalesTotalResponse) -> int:
        return (total.data_final - total.data_inicial).days + 1

    notes = []
    if days(current) != days(base):
        notes.append(f"Os períodos têm durações diferentes: {days(current)} e {days(base)} dias.")
    if current.data_inicial <= base.data_final and base.data_inicial <= current.data_final:
        notes.append("Os períodos têm dias em comum, contados nos dois.")
    return ComparisonResponse(
        atual=current,
        base=base,
        diferenca_valor=difference if complete else None,
        diferenca_quantidade=current.quantidade - base.quantidade if complete else None,
        variacao_percentual=percent,
        motivo=reason,
        aviso=" ".join(notes) or None,
    )


async def comparison_of(use: Company, current: tuple[date, date], base: tuple[date, date]) -> ComparisonResponse:
    """Dois períodos na mesma autorização e pela mesma regra: de outro modo, a diferença poderia ser da regra."""
    for period in (current, base):
        only_valid_period(*period)
    await use.require(Permission.VIEW_REVENUE)
    rules = await use.rules()

    async def compute(bling: BlingReader) -> ComparisonResponse:
        catalog = await fetch_statuses(bling)
        return compare(*[(await compute_totals(bling, *period, [rules], catalog))[0] for period in (current, base)])

    found = await use.run(Permission.VIEW_REVENUE, compute)
    replaced = (await use.rules()).id != rules.id
    found.atual.regra.substituida = found.base.regra.substituida = replaced
    return found


class NamedPeriod(BaseModel):
    nome: Relative
    data_inicial: date
    data_final: date


class RelativePeriodsResponse(BaseModel):
    """“Hoje”, “esta semana”, “ontem” e os outros nomes, em datas. Só os que a empresa disse o que são."""

    fuso: str | None
    periodos: list[NamedPeriod]


async def periods_of(use: Company, now: datetime, rules: RulesVersion | None = None) -> RelativePeriodsResponse:
    """`rules` é a versão que quem pergunta já leu e vai usar até o fim. Sem ela, vale a que estiver em vigor."""
    await use.require(Permission.VIEW_ORDERS)
    defined = (rules or await use.rules()).policy.periodos
    if defined is None:
        return RelativePeriodsResponse(fuso=None, periodos=[])
    found = {name: relative_period(defined, name, now) for name in defined_periods(defined)}
    return RelativePeriodsResponse(
        fuso=defined.fuso,
        periodos=[NamedPeriod(nome=name, data_inicial=start, data_final=end) for name, (start, end) in found.items()],
    )
