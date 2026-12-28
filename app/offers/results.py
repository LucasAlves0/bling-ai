"""O que aconteceu com as sugestões: quem viu, o que respondeu e como a venda terminou.

Tudo aqui é **observado**. A peça ter entrado depois da sugestão não prova que entrou por causa dela, e nenhum número
daqui pode ser mostrado como venda gerada pelo Teseu.
"""

import uuid
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import func, select, text

from app.access.context import Identity, company_transaction
from app.access.permissions import Permission
from app.database.engine import Database
from app.database.models import OfferDecision
from app.integrations.destination import Refusal
from app.offers.engine import Reason
from app.offers.evaluation import Outcome

LIMIT = 20_000


class Answer(StrEnum):
    OFFERED = "offered"
    DISMISSED = "dismissed"
    INCOMPATIBLE = "incompatible"


class Ending(StrEnum):
    """Como a venda está, e o que houve com a peça sugerida nela. Uma sugestão tem exatamente um destes."""

    PENDING = "em_andamento"
    UNKNOWN = "inconclusiva"  # em dúvida, de outra conexão ou parada: ninguém vai confirmar
    MOVED = "mudou_de_unidade"  # o que ela virou é assunto da outra unidade, e não chega aqui
    CANCELLED = "cancelada"
    # As de baixo são de vendas finalizadas.
    INCLUDED = "incluida_depois"  # entrou depois da sugestão e estava na versão finalizada
    REMOVED = "incluida_e_retirada"
    MISSING = "nao_incluida"
    ALREADY = "ja_estava"  # o Bling diz que entrou antes de a pessoa ver a sugestão
    UNCLEAR = "momento_desconhecido"
    OTHER_SELLER = "outro_vendedor"


# Só estas dizem algo sobre a peça depois da sugestão. As outras ficam de fora da conta, e a tela diz quantas são.
COMPARABLE = frozenset({Ending.INCLUDED, Ending.REMOVED, Ending.MISSING})


def ending(row: Any) -> Ending:
    """`row` é uma linha de `offer_results`, da migração 0040."""
    if row.moved:
        return Ending.MOVED
    if row.stage in ("cancelled", "deleted"):
        return Ending.CANCELLED
    if row.doubt or row.stage not in ("open", "finished"):
        return Ending.UNKNOWN
    if row.stage == "open":
        return Ending.PENDING if row.followed else Ending.UNKNOWN
    if not row.same_seller:
        return Ending.OTHER_SELLER
    if row.added_when is None:
        if row.present:
            return Ending.UNCLEAR
        return Ending.MISSING if row.complete else Ending.UNKNOWN  # a peça sem código pode ser a sugerida
    if row.added_when != "after":
        return Ending.ALREADY if row.added_when == "before" else Ending.UNCLEAR
    return Ending.INCLUDED if row.present else Ending.REMOVED


@dataclass(frozen=True)
class Entry:
    """Uma sugestão, para o histórico."""

    id: uuid.UUID
    created_at: datetime
    order: str | None
    unit: str
    person: str
    rule: str
    trigger: str
    offer: str
    delivered: bool
    received: bool  # o navegador recebeu o aviso; não quer dizer que alguém viu
    seen: bool
    answers: tuple[Answer, ...]
    ending: Ending
    unit_id: uuid.UUID | None = None
    person_id: uuid.UUID | None = None


@dataclass(frozen=True)
class Totals:
    emitted: int
    delivered: int
    received: int
    seen: int
    answers: dict[Answer, int]
    unanswered: int  # das vistas
    answered_unseen: int  # responderam quando a venda já tinha andado: não dizem nada sobre ela
    endings: dict[Ending, int]  # das vistas

    @property
    def included(self) -> int:
        return self.endings.get(Ending.INCLUDED, 0)

    @property
    def comparable(self) -> int:
        """O denominador: vendas finalizadas, da mesma pessoa, em que se sabe o que houve com a peça."""
        return sum(self.endings.get(one, 0) for one in COMPARABLE)

    @classmethod
    def of(cls, entries: Iterable[Entry]) -> "Totals":
        found = list(entries)
        seen = [one for one in found if one.seen]
        return cls(
            emitted=len(found),
            delivered=sum(one.delivered for one in found),
            received=sum(one.received for one in found),
            seen=len(seen),
            answers=dict(Counter(answer for one in seen for answer in one.answers)),
            unanswered=sum(not one.answers for one in seen),
            answered_unseen=sum(bool(one.answers) and not one.seen for one in found),
            endings=dict(Counter(one.ending for one in seen)),
        )


@dataclass(frozen=True)
class RuleTotals:
    rule: uuid.UUID
    title: str  # o da versão mais nova que aparece no período
    totals: Totals


@dataclass(frozen=True)
class Results:
    opportunities: int | None  # nulo para quem só alcança unidades: a avaliação não guarda a unidade
    silent: int  # decididas em silêncio: ninguém as viu, e ficam fora de tudo
    cut: bool
    totals: Totals
    rules: tuple[RuleTotals, ...]
    entries: tuple[Entry, ...]  # as que chegaram a alguém ou poderiam ter chegado, da mais nova para a mais antiga


# Uma venda com X, sem Y e com uma regra que servia. O que faltou depois disso não muda a oportunidade.
_MATCHED = frozenset(
    {Outcome.OFFERED, Outcome.SILENT, Outcome.NO_SOURCE, "avisos_desligados", "venda_mudou", "regra_mudou"}
    | {"modo_mudou", "regras_mudaram", "estoque_mudou", "estoque_antigo"}
    | {"destino_mudou", "pessoa_pausou", *Refusal}
) - {Refusal.NO_CONNECTION, Refusal.OLD_CONNECTION}
_STOCK = frozenset({Reason.STOCK_UNKNOWN, Reason.STOCK_SHORT})


def is_opportunity(outcome: str | None, refusals: dict[str, int] | None) -> bool:
    return outcome in _MATCHED or bool(_STOCK & set(refusals or {}))


def _entry(row: Any) -> Entry:
    return Entry(
        id=row.id,
        created_at=row.created_at,
        order=row.number,
        unit=row.unit,
        person=row.person,
        rule=row.title,
        trigger=row.trigger,
        offer=row.offer,
        delivered=row.delivered,
        received=row.received,
        seen=row.seen,
        answers=tuple(map(Answer, row.answers)),
        ending=ending(row),
        unit_id=row.unit_id,
        person_id=row.person_id,
    )


async def read_results(database: Database, identity: Identity, period: timedelta) -> Results:
    async with company_transaction(database, identity) as operation:
        whole = operation.access.units_for(Permission.VIEW_OFFER_RESULTS) is None
        since = await operation.session.scalar(select(func.clock_timestamp())) - period
        call = text("SELECT * FROM offer_results(:since, :limit)")
        rows = (await operation.session.execute(call, {"since": since, "limit": LIMIT})).all()
        decisions = []
        if whole:
            kept = OfferDecision
            asked = select(kept.sale_id, kept.outcome, kept.refusals).where(
                kept.company_id == identity.company_id, kept.created_at > since
            )
            decisions = (await operation.session.execute(asked.order_by(kept.created_at.desc()).limit(LIMIT))).all()
    live = [(row, _entry(row)) for row in rows if row.live]
    rules: dict[uuid.UUID, tuple[str, list[Entry]]] = {}
    for row, entry in live:
        rules.setdefault(row.rule, (row.title, []))[1].append(entry)
    return Results(
        # Uma venda pode ter várias decisões, uma por aviso: ela é uma oportunidade só.
        opportunities=len({sale for sale, *found in decisions if is_opportunity(*found)}) if whole else None,
        silent=len(rows) - len(live),
        cut=LIMIT in (len(rows), len(decisions)),
        totals=Totals.of(entry for _, entry in live),
        rules=tuple(RuleTotals(rule, title, Totals.of(entries)) for rule, (title, entries) in rules.items()),
        entries=tuple(entry for _, entry in live),
    )
