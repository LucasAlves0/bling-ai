"""O que uma regra de negócio diz, e como ela se aplica a uma conta do Bling. Só regras, sem banco nem rede.

O que a empresa ainda não decidiu fica vazio aqui e aparece como não configurado: nada é preenchido por suposição.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, available_timezones

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.sales_orders import normalize_label


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class StatusRef(_Strict):
    """Uma situação pelo nome na conta. O ID só é preciso quando a conta tem duas com o mesmo nome."""

    nome: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80, pattern=r"^[^\x00-\x1f]*$")
    ]
    id: Annotated[int, Field(ge=1)] | None = None


def _known_zone(name: str) -> str:
    if name not in available_timezones():
        raise ValueError("fuso horário desconhecido")
    return name


class WeekStart(StrEnum):
    MONDAY = "segunda"
    SUNDAY = "domingo"


class PeriodEnd(StrEnum):
    TODAY = "hoje"  # do começo da semana ou do mês até hoje
    WHOLE = "fim"  # a semana ou o mês inteiro, com os dias que ainda não chegaram


class PreviousPeriods(StrEnum):
    CALENDAR = "calendario"  # o dia, a semana ou o mês do calendário logo antes do atual, inteiros


class RelativePeriods(_Strict):
    """O que “hoje”, “esta semana” e “este mês” querem dizer. Ou tudo está decidido, ou nenhum deles é oferecido.

    `anteriores` é uma decisão à parte: “semana passada” também pode querer dizer os últimos sete dias.
    """

    fuso: Annotated[str, AfterValidator(_known_zone)]
    semana_comeca_em: WeekStart
    vai_ate: PeriodEnd
    anteriores: PreviousPeriods | None = None  # vazio: a empresa ainda não disse, e a aplicação pergunta as datas


Statuses = Annotated[tuple[StatusRef, ...], Field(max_length=50)]


class Policy(_Strict):
    """`valor`, `data` e `agrupamento` só têm as opções que o contrato lido do Bling sustenta."""

    incluidas: Annotated[Statuses, Field(min_length=1)]
    excluidas: Statuses = ()  # ficariam fora de qualquer jeito; escrevê-las impede que entrem por engano
    # Ficar fora do total é uma conta; a venda ter sido cancelada é outra coisa. Uma devolução está fora e aconteceu.
    canceladas: Statuses = ()  # vazio: a empresa ainda não disse quais são, e nenhuma é chamada de cancelada
    abertas: Statuses = ()  # vazio: a empresa ainda não disse o que é um pedido em aberto
    valor: Literal["total"] = "total"
    data: Literal["data"] = "data"
    agrupamento: Literal["consolidado"] = "consolidado"
    periodos: RelativePeriods | None = None
    mais_vendidos_por: Literal["quantidade", "valor"] | None = None  # vazio: a aplicação pergunta a cada vez

    def _cited(self) -> tuple[StatusRef, ...]:
        return *self.incluidas, *self.excluidas, *self.canceladas, *self.abertas

    @model_validator(mode="after")
    def _each_status_in_one_group(self) -> "Policy":
        chosen = [(normalize_label(s.nome), s.id) for s in self._cited()]
        names = [name for name, _ in chosen]
        for name, status_id in chosen:
            # Duas com o mesmo nome só se distinguem pelo ID: sem ele, uma das duas valeria por ambas.
            if not name or chosen.count((name, status_id)) > 1 or (status_id is None and names.count(name) > 1):
                raise ValueError("uma situação aparece mais de uma vez")
        return self


# Decisão do proprietário em 22/12/2026 (docs/BUSINESS_RULES.md). O que ele não decidiu continua vazio.
INITIAL = Policy(incluidas=(StatusRef(nome="Atendido"),))


class Problem(StrEnum):
    MISSING = "ausente"
    AMBIGUOUS = "ambigua"


@dataclass(frozen=True)
class StatusProblem:
    nome: str
    problema: Problem


@dataclass(frozen=True)
class Resolution:
    """As situações da regra em uma conta. Os IDs são os do catálogo lido agora."""

    included: frozenset[int]
    excluded: frozenset[int]
    cancelled: frozenset[int]
    open: frozenset[int]
    problems: tuple[StatusProblem, ...]
    blocking: tuple[StatusProblem, ...]  # as que impedem um total: falta saber o que somar


def _find(wanted: Iterable[StatusRef], statuses: list[dict[str, Any]]) -> tuple[frozenset[int], list[StatusProblem]]:
    ids, problems = set(), []
    for status in wanted:
        found = {
            known["id"]
            for known in statuses
            if normalize_label(known["nome"]) == normalize_label(status.nome) and status.id in (None, known["id"])
        }
        if len(found) == 1:
            ids |= found
        else:
            problems.append(StatusProblem(status.nome, Problem.AMBIGUOUS if found else Problem.MISSING))
    return frozenset(ids), problems


def resolve(policy: Policy, statuses: list[dict[str, Any]]) -> Resolution:
    included, blocking = _find(policy.incluidas, statuses)
    excluded, unknown = _find(policy.excluidas, statuses)
    cancelled, lost = _find(policy.canceladas, statuses)
    opened, unclear = _find(policy.abertas, statuses)
    problems = (*blocking, *unknown, *lost, *unclear)
    return Resolution(included, excluded, cancelled, opened, problems, tuple(blocking))


class Relative(StrEnum):
    TODAY = "hoje"
    WEEK = "semana"
    MONTH = "mes"
    YESTERDAY = "ontem"
    LAST_WEEK = "semana_passada"
    LAST_MONTH = "mes_passado"


PREVIOUS = frozenset({Relative.YESTERDAY, Relative.LAST_WEEK, Relative.LAST_MONTH})


def defined_periods(rules: RelativePeriods) -> tuple[Relative, ...]:
    """Os nomes que a empresa definiu."""
    return tuple(one for one in Relative if one not in PREVIOUS or rules.anteriores is not None)


def relative_period(rules: RelativePeriods, wanted: Relative, now: datetime) -> tuple[date, date]:
    """As datas de um período relativo no fuso da empresa. `now` precisa ter fuso."""
    if now.tzinfo is None:
        raise ValueError("o momento precisa ter um fuso")
    if wanted not in defined_periods(rules):
        raise ValueError("a empresa não definiu este período")
    today = now.astimezone(ZoneInfo(rules.fuso)).date()
    if wanted is Relative.TODAY:
        return today, today
    if wanted is Relative.YESTERDAY:
        return today - timedelta(days=1), today - timedelta(days=1)
    passed = today.weekday() if rules.semana_comeca_em is WeekStart.MONDAY else (today.weekday() + 1) % 7
    if wanted is Relative.LAST_WEEK:
        return today - timedelta(days=passed + 7), today - timedelta(days=passed + 1)
    if wanted is Relative.LAST_MONTH:
        end = today.replace(day=1) - timedelta(days=1)
        return end.replace(day=1), end
    if wanted is Relative.WEEK:
        start = today - timedelta(days=passed)
        end = start + timedelta(days=6)
    else:
        start = today.replace(day=1)
        end = (start + timedelta(days=31)).replace(day=1) - timedelta(days=1)
    return start, today if rules.vai_ate is PeriodEnd.TODAY else end
