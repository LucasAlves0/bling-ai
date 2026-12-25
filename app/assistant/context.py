"""O que uma pergunta aproveita da anterior: só os critérios de uma consulta, e nunca o que ela trouxe.

Vale dentro de uma conversa. Não é memória: outra conversa começa do zero, e apagar a conversa apaga isto junto.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import func, select

from app.access.context import Identity, company_transaction
from app.access.permissions import Permission, Reach
from app.assistant.conversations import State, Turn
from app.assistant.heard import another_unit
from app.assistant.phrases import fold
from app.database.engine import Database
from app.database.models import Unit
from app.products.source import SearchBy
from app.sales_service import StatusGroup

MAX_TURNS = 6  # as mesmas que o modelo recebe
_OTHER = {"outra", "a outra", "outra unidade", "a outra unidade", "outra loja", "a outra loja"}


@dataclass(frozen=True)
class Lookup:
    """Os critérios de uma consulta, como foram conferidos e usados. Nenhum resultado, e nenhuma permissão."""

    tool: str
    start: date | None = None
    end: date | None = None
    group: StatusGroup | None = None
    by: SearchBy | None = None
    text: str | None = None
    unit: UUID | None = None
    rules: int | None = None  # a versão da regra da empresa que foi usada
    generation: int | None = None  # a conta do Bling em que o produto foi procurado

    def stored(self) -> dict[str, Any]:
        found = {
            "ferramenta": self.tool,
            "data_inicial": self.start and self.start.isoformat(),
            "data_final": self.end and self.end.isoformat(),
            "grupo": self.group,
            "por": self.by,
            "texto": self.text,
            "unidade": self.unit and str(self.unit),
            "regra": self.rules,
            "geracao": self.generation,
        }
        return {key: value for key, value in found.items() if value is not None}

    def summary(self) -> str:
        """Para o modelo saber o que pode continuar. Só o que a própria pessoa disse, sem nomes de unidade."""
        parts = [self.tool]
        if self.start and self.end:
            parts.append(f"de {self.start.isoformat()} a {self.end.isoformat()}")
        if self.group:
            parts.append(f"grupo {self.group.value}")
        if self.text:
            parts.append(f"produto “{self.text}”")
        if self.unit:
            parts.append("em uma unidade")
        return ", ".join(parts)


def read(kept: Any) -> Lookup | None:
    """O que está guardado, ou nada: uma forma antiga ou desconhecida não é adivinhada."""
    try:
        start, end = kept.get("data_inicial"), kept.get("data_final")
        if (start is None) != (end is None):
            return None
        return Lookup(
            kept["ferramenta"],
            date.fromisoformat(start) if start else None,
            date.fromisoformat(end) if end else None,
            StatusGroup(kept["grupo"]) if "grupo" in kept else None,
            SearchBy(kept["por"]) if "por" in kept else None,
            kept.get("texto"),
            UUID(kept["unidade"]) if "unidade" in kept else None,
            kept.get("regra"),
            kept.get("geracao"),
        )
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


@dataclass(frozen=True)
class Before:
    """A última consulta da conversa. `lost`: houve uma, mas a pessoa já não pode ver os dados dela."""

    lookup: Lookup | None = None
    lost: bool = False


def before(turns: Sequence[Turn]) -> Before:
    for turn in reversed(turns[-MAX_TURNS:]):
        answer = turn.answer
        if answer is None or answer.state is not State.DONE:
            continue
        if answer.withheld:
            return Before(lost=True)
        if found := read((answer.detail or {}).get("consulta")):
            return Before(found)
    return Before()


# --- unidades --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Place:
    id: UUID
    name: str


async def places(database: Database, who: Identity, permission: Permission) -> tuple[Place, ...]:
    """As unidades ativas que a pessoa alcança agora. As outras não existem para ela, nem pelo nome."""
    async with company_transaction(database, who) as operation:
        reach = operation.access.reach(permission)
        query = select(Unit.id, Unit.name).where(Unit.company_id == who.company_id, Unit.deactivated_at.is_(None))
        if reach is not Reach.COMPANY:
            query = query.where(Unit.id.in_(operation.access.units if reach else ()))
        rows = await operation.session.execute(query.order_by(func.lower(Unit.name)))
        return tuple(Place(*row) for row in rows)


def pick(found: Sequence[Place], said: str, message: str, previous: UUID | None) -> Place | str:
    """A unidade de que a pessoa falou, ou a pergunta a fazer. O nome precisa estar na mensagem."""
    name = fold(said).strip()
    if name in _OTHER:
        if not another_unit(message):
            return which(found)
        others = [one for one in found if one.id != previous]
        if len(others) == len(found) or len(others) > 1:  # sem uma unidade anterior, "outra" não diz qual
            return which(found)
        return others[0] if others else "Não encontrei outra unidade entre as suas."
    if not name or name not in fold(message):
        return which(found)
    same = [one for one in found if fold(one.name) == name]
    close = same or [one for one in found if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", fold(one.name))]
    if len(close) == 1:
        return close[0]
    return which(close) if close else "Não encontrei essa unidade entre as suas. " + which(found)


def which(found: Sequence[Place]) -> str:
    if not found:
        return "Nenhuma unidade está ligada a você."
    return "De qual unidade? " + ", ".join(one.name for one in found[:10]) + "."
