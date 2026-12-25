"""Quando uma regra "quem leva X pode precisar de Y" vale para uma venda. Só regras: sem banco, Bling ou IA.

Cada condição é conferida por extenso, e o que não se sabe reprova. A mesma função decide na simulação da tela, na
avaliação silenciosa e no aviso: se fossem três, a simulação não provaria nada.
"""

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum


class Compatibility(StrEnum):
    UNKNOWN = "unknown"
    CONFIRMED = "confirmed"
    INCOMPATIBLE = "incompatible"


class Reason(StrEnum):
    """Por que não sugerir. A ordem é a da conferência."""

    DOUBT = "venda_com_duvida"
    NOT_OPEN = "venda_nao_aberta"
    NO_UNIT = "sem_unidade"
    INCOMPLETE = "itens_incompletos"  # um item sem código: não há como provar que Y não está na venda
    PAUSED = "regra_pausada"
    PERIOD = "fora_da_vigencia"
    OLD_CONNECTION = "conexao_antiga"
    OTHER_UNIT = "outra_unidade"
    COMPATIBILITY = "compatibilidade_nao_confirmada"
    WITHOUT_X = "sem_o_produto_x"
    WITH_Y = "produto_y_ja_incluido"
    STOCK_UNKNOWN = "estoque_desconhecido"
    STOCK_SHORT = "estoque_insuficiente"


@dataclass(frozen=True)
class Rule:
    """Uma versão de uma regra, com o que ela exige."""

    id: uuid.UUID  # da versão
    rule: uuid.UUID
    title: str
    trigger: str  # X, pelo código interno do Bling
    offer: str  # Y
    unit: uuid.UUID | None  # None: qualquer unidade
    compatibility: Compatibility
    min_stock: Decimal
    priority: int  # 1 vem primeiro
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    paused: bool = False
    holds: bool = True  # falso: a empresa conectou de novo, e os códigos podem ser de outra conta


@dataclass(frozen=True)
class Line:
    product: str | None
    quantity: Decimal | None


@dataclass(frozen=True)
class SaleFacts:
    """O que se sabe da venda no momento da decisão."""

    open: bool
    doubt: bool
    unit: uuid.UUID | None
    lines: tuple[Line, ...]


@dataclass(frozen=True)
class Check:
    reason: Reason
    passed: bool


@dataclass(frozen=True)
class Verdict:
    rule: Rule
    checks: tuple[Check, ...]

    @property
    def refused(self) -> Reason | None:
        return next((check.reason for check in self.checks if not check.passed), None)


def about_sale(sale: SaleFacts) -> tuple[Check, ...]:
    """O que impede qualquer sugestão, seja qual for a regra."""
    return (
        Check(Reason.DOUBT, not sale.doubt),
        Check(Reason.NOT_OPEN, sale.open),
        Check(Reason.NO_UNIT, sale.unit is not None),
        Check(Reason.INCOMPLETE, bool(sale.lines) and all(line.product for line in sale.lines)),
    )


def about_rule(rule: Rule, sale: SaleFacts, now: datetime) -> tuple[Check, ...]:
    """O que se decide sem consultar o estoque."""
    in_period = (rule.starts_at is None or rule.starts_at <= now) and (rule.ends_at is None or now < rule.ends_at)
    has_x = any(line.product == rule.trigger and (line.quantity or 0) > 0 for line in sale.lines)
    # Uma linha de Y com quantidade zero ou desconhecida ainda é Y na venda.
    has_y = any(line.product == rule.offer for line in sale.lines)
    return (
        Check(Reason.PAUSED, not rule.paused),
        Check(Reason.PERIOD, in_period),
        Check(Reason.OLD_CONNECTION, rule.holds),
        Check(Reason.OTHER_UNIT, rule.unit is None or rule.unit == sale.unit),
        Check(Reason.COMPATIBILITY, rule.compatibility is Compatibility.CONFIRMED),
        Check(Reason.WITHOUT_X, has_x),
        Check(Reason.WITH_Y, not has_y),
    )


def about_stock(rule: Rule, available: Decimal | None) -> tuple[Check, ...]:
    """`available` é o disponível somado dos depósitos da unidade; None se faltar o saldo de qualquer um deles."""
    known = available is not None
    return Check(Reason.STOCK_UNKNOWN, known), Check(Reason.STOCK_SHORT, known and available >= rule.min_stock)


def judge(rule: Rule, sale: SaleFacts, available: Decimal | None, now: datetime) -> Verdict:
    return Verdict(rule, (*about_sale(sale), *about_rule(rule, sale, now), *about_stock(rule, available)))


def in_order(rules: Iterable[Rule]) -> list[Rule]:
    """Uma sugestão por venda: vale a de menor prioridade. No empate, a regra criada primeiro, sempre a mesma."""
    return sorted(rules, key=lambda rule: (rule.priority, rule.unit is None, rule.rule))


def winner(verdicts: Sequence[Verdict]) -> Verdict | None:
    allowed = {verdict.rule.id: verdict for verdict in verdicts if verdict.refused is None}
    chosen = in_order(verdict.rule for verdict in allowed.values())
    return allowed[chosen[0].id] if chosen else None
