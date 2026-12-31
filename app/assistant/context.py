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
from app.assistant.erp import ERP, valid
from app.assistant.heard import another_unit
from app.assistant.meaning import MAX_HORIZON, MAX_TOP, Operation
from app.assistant.phrases import fold
from app.database.engine import Database
from app.database.models import Unit
from app.products.analysis import Metric
from app.products.source import SearchBy
from app.sales_service import StatusGroup

# Os campos de `app.knowledge.answers.Asked` e o nome com que cada um fica guardado. Um que falte aqui faria a consulta
# inteira ser recusada na releitura, e a conversa voltaria a uma pergunta mais antiga.
TECHNICAL_FIELDS = {
    "about": "assunto", "part": "peca", "other": "outra", "model": "modelo", "brand": "marca",
    "part_brand": "marca_da_peca", "label": "etiqueta", "revision": "revisao", "voltage": "tensao",
    "category": "aparelho", "error": "erro", "words": "texto",
    "other_brand": "marca_da_outra", "mutual": "sem_sentido",
}  # fmt: skip
ERP_FIELDS = frozenset({"assunto", "situacao", "tipo", "data", "nome", "prazo"})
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
    # De uma análise. Os produtos são só identidades, na ordem em que a resposta os mostrou: nenhum nome nem número.
    operations: tuple[Operation, ...] = ()
    metric: Metric | None = None
    top: int | None = None
    base: tuple[date, date] | None = None  # o outro período, de uma comparação ou da lista que veio antes desta
    products: tuple[str, ...] = ()
    focus: str | None = None  # o produto de que a resposta falou por último
    among: bool = False  # a conta foi só sobre `products`, e não sobre todos os vendidos
    horizon: int | None = None
    waits: str | None = None  # o que a aplicação perguntou: a próxima mensagem pode trazer só isso
    codes: tuple[str, ...] = ()  # como a pessoa escreveu, enquanto uma pergunta espera a resposta
    pick: int | None = None  # a posição pedida na lista que ainda vai ser montada
    sales: bool = False  # `products` ou `focus` saíram de uma conta de vendas, e dizem algo sobre elas
    technical: tuple[tuple[str, str], ...] = ()  # o que foi dito sobre uma peça e um aparelho, para a base técnica
    erp: tuple[tuple[str, str], ...] = ()  # o assunto, a situação e o nome de uma consulta aos outros módulos do Bling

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
            "operacoes": list(self.operations) or None,
            "medida": self.metric,
            "quantos": self.top,
            "base": [one.isoformat() for one in self.base] if self.base else None,
            "produtos": list(self.products) or None,
            "destaque": self.focus,
            "entre_eles": self.among or None,
            "prazo": self.horizon,
            "espera": self.waits,
            "codigos": list(self.codes) or None,
            "posicao": self.pick,
            "de_vendas": self.sales or None,
            "tecnica": dict(self.technical) or None,
            "bling": dict(self.erp) or None,
        }
        return {key: value for key, value in found.items() if value is not None}

    def summary(self) -> str:
        """Para o modelo saber o que pode continuar. Só o que a própria pessoa disse, sem nomes de unidade."""
        parts = [self.tool, *(one.value for one in self.operations)]
        if self.start and self.end:
            parts.append(f"de {self.start.isoformat()} a {self.end.isoformat()}")
        if self.base:
            parts.append(f"e de {self.base[0].isoformat()} a {self.base[1].isoformat()}")
        if self.products:
            parts.append("com uma lista de produtos")
        if self.focus:
            parts.append("com um produto em destaque")
        if self.group:
            parts.append(f"grupo {self.group.value}")
        if self.technical:
            parts.append("; ".join(f"{name} {value}" for name, value in self.technical))
        elif self.text:
            parts.append(f"produto “{self.text}”")
        if self.erp:  # um nome procurado fica de fora: o modelo não precisa dele para continuar
            parts.append("; ".join(f"{name} {value}" for name, value in self.erp if name != "nome"))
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
            **_analysis(kept),
        )
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def _analysis(kept: dict[str, Any]) -> dict[str, Any]:
    """Os campos de uma análise. Em uma conversa temporária eles voltam da página: a forma é conferida, e os produtos
    são procurados de novo no cadastro antes de qualquer conta."""
    products, codes, focus = kept.get("produtos", []), kept.get("codigos", []), kept.get("destaque")
    top, horizon, pick = kept.get("quantos"), kept.get("prazo"), kept.get("posicao")
    for some in (products, codes):
        if not isinstance(some, list) or len(some) > MAX_TOP or len(set(some)) != len(some):
            raise ValueError
    for one in (*products, *codes, *([focus] if focus is not None else []), kept.get("espera", "x")):
        if not isinstance(one, str) or not 1 <= len(one) <= 60:
            raise ValueError
    for number, most in ((top, MAX_TOP), (horizon, MAX_HORIZON), (pick, MAX_TOP)):
        if number is not None and (type(number) is not int or not (1 <= number <= most or number == -1 == pick)):
            raise ValueError
    technical = kept.get("tecnica", {})
    if not isinstance(technical, dict) or not technical.keys() <= {*TECHNICAL_FIELDS.values()}:
        raise ValueError
    erp = kept.get("bling", {})
    if not isinstance(erp, dict) or not erp.keys() <= ERP_FIELDS:
        raise ValueError
    if any(not isinstance(one, str) or not 1 <= len(one) <= 60 for one in (*technical.values(), *erp.values())):
        raise ValueError
    if (kept.get("ferramenta") == ERP or erp) and not valid(erp):
        raise ValueError
    start, end = kept.get("base", (None, None))
    return {
        "operations": tuple(Operation(one) for one in kept.get("operacoes", [])),
        "metric": Metric(kept["medida"]) if "medida" in kept else None,
        "top": top,
        "base": (date.fromisoformat(start), date.fromisoformat(end)) if start else None,
        "products": tuple(products),
        "focus": focus,
        "among": kept.get("entre_eles") is True,
        "horizon": horizon,
        "waits": kept.get("espera"),
        "codes": tuple(codes),
        "pick": pick,
        "sales": kept.get("de_vendas") is True,
        "technical": tuple(technical.items()),
        "erp": tuple(erp.items()),
    }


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
        if (kept := (answer.detail or {}).get("consulta")) is not None:
            return Before(read(kept))  # uma que não pôde ser lida não faz valer outra, mais antiga
        if only_the_web(answer.detail):  # “e ela serve?” fala do que foi pesquisado, e não da peça de antes
            return Before()
    return Before()


def only_the_web(detail: dict[str, Any] | None) -> bool:
    """Uma pesquisa na internet não deixa nada a continuar: o que as páginas dizem não fica guardado."""
    return "referencias" in (detail or {}) and "consulta" not in detail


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
