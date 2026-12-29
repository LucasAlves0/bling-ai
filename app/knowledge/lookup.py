"""As consultas ao conhecimento em vigor. Primeiro o código exato; a semelhança só ajuda a achar, e nunca prova nada.

Tudo é PostgreSQL: um código é uma linha de um índice comum, e um texto, uma busca por palavras. Uma busca por
significado (embeddings) entraria aqui, como outra forma de achar registros em `Shelf.by_words`, e continuaria sem
decidir se uma peça serve: quem decide é app/knowledge/answers.py, sobre o registro inteiro.
"""

from collections import OrderedDict
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant.phrases import fold
from app.database.models import KnowledgeCandidate, KnowledgeCode, KnowledgeEntry, KnowledgePublication
from app.knowledge.contract import normalize

PART_CODES = ("oem_code", "aftermarket_code", "commercial_code", "gtin")
NEAR = 5
_SHORTEST_NEAR = 4  # menos que isto, quase tudo se parece


@dataclass(frozen=True)
class Record:
    id: UUID
    kind: str
    brand: str
    category: str
    title: str
    body: dict[str, Any]


class Shelf(Protocol):
    """O que as respostas precisam da base. Os testes usam uma em memória, com a mesma publicação fictícia."""

    async def by_code(self, code: str, kinds: Collection[str]) -> list[Record]: ...

    async def near(self, code: str, kinds: Collection[str]) -> list[str]: ...

    async def by_words(self, words: str, kinds: Collection[str], limit: int, offset: int = 0) -> list[Record]: ...

    async def about(self, records: Collection[UUID], kinds: Collection[str]) -> list[Record]: ...

    async def get(self, records: Collection[UUID]) -> list[Record]: ...

    async def brands(self) -> frozenset[str]: ...


# O conteúdo de uma publicação não muda, então as marcas dela também não: a chave é a própria publicação, e uma nova
# nunca lê as da anterior. Só nomes de marcas, iguais para todas as empresas.
_brands: OrderedDict[UUID, frozenset[str]] = OrderedDict()
_BRANDS_KEPT = 4


class Published:
    """A publicação em vigor, na transação de quem pergunta."""

    def __init__(self, session: AsyncSession, publication: KnowledgePublication) -> None:
        self._session, self.publication = session, publication
        self._columns = (
            KnowledgeEntry.record_id,
            KnowledgeEntry.kind,
            KnowledgeEntry.brand,
            KnowledgeEntry.category,
            KnowledgeEntry.title,
            KnowledgeEntry.body,
        )

    async def _read(self, query: Any) -> list[Record]:
        return [Record(*row) for row in await self._session.execute(query)]

    def _mine(self, *columns: Any) -> Any:
        return select(*(columns or self._columns)).where(KnowledgeEntry.publication_id == self.publication.id)

    async def by_code(self, code: str, kinds: Collection[str]) -> list[Record]:
        if not (wanted := normalize(code)):
            return []
        found = select(KnowledgeCode.record_id).where(
            KnowledgeCode.publication_id == self.publication.id,
            KnowledgeCode.code == wanted,
            KnowledgeCode.kind.in_(kinds),
        )
        return await self._read(
            self._mine()
            .where(KnowledgeEntry.record_id.in_(found))
            .order_by(KnowledgeEntry.brand, KnowledgeEntry.title, KnowledgeEntry.record_id)
            .limit(MOST)
        )

    async def near(self, code: str, kinds: Collection[str]) -> list[str]:
        """Códigos sem os mesmos zeros da frente, ou que só começam igual. São outros códigos, e a resposta diz isso."""
        wanted = normalize(code)
        start = wanted.lstrip("0")
        if len(start) < _SHORTEST_NEAR:
            return []
        bare = func.ltrim(KnowledgeCode.code, "0")
        rows = await self._session.scalars(
            select(KnowledgeCode.code)
            .where(
                KnowledgeCode.publication_id == self.publication.id,
                KnowledgeCode.kind.in_(kinds),
                or_(bare == start, bare.like(f"{start}%")),  # só letras e números: nada para escapar
                KnowledgeCode.code != wanted,
            )
            .group_by(KnowledgeCode.code)
            .order_by(func.length(KnowledgeCode.code), KnowledgeCode.code)
            .limit(NEAR)
        )
        return list(rows)

    async def by_words(self, words: str, kinds: Collection[str], limit: int, offset: int = 0) -> list[Record]:
        query = func.websearch_to_tsquery("portuguese", fold(words))
        return await self._read(
            self._mine()
            .where(KnowledgeEntry.kind.in_(kinds), KnowledgeEntry.search.bool_op("@@")(query))
            .order_by(func.ts_rank(KnowledgeEntry.search, query).desc(), KnowledgeEntry.title, KnowledgeEntry.record_id)
            .limit(limit)
            .offset(offset)
        )

    async def about(self, records: Collection[UUID], kinds: Collection[str]) -> list[Record]:
        if not records:
            return []
        return await self._read(
            self._mine()
            .where(KnowledgeEntry.refs.overlap(list(records)), KnowledgeEntry.kind.in_(kinds))
            .order_by(KnowledgeEntry.brand, KnowledgeEntry.title, KnowledgeEntry.record_id)
            .limit(MOST)
        )

    async def get(self, records: Collection[UUID]) -> list[Record]:
        if not records:
            return []
        return await self._read(self._mine().where(KnowledgeEntry.record_id.in_(records)).limit(MOST))

    async def brands(self) -> frozenset[str]:
        key = self.publication.id
        if key not in _brands:
            rows = await self._session.scalars(self._mine(KnowledgeEntry.brand).distinct())
            _brands[key] = frozenset(filter(None, rows))
            while len(_brands) > _BRANDS_KEPT:
                _brands.popitem(last=False)
        return _brands[key]


MOST = 200  # registros de uma consulta: mais que isto não cabe em uma resposta, e ela diz que parou


async def candidates(
    session: AsyncSession, publication: KnowledgePublication, search: str, limit: int, offset: int
) -> Sequence[KnowledgeCandidate]:
    """Os que ninguém verificou, pelo código exato ou pelas palavras. Só a tela de curadoria os pede."""
    query = select(KnowledgeCandidate).where(KnowledgeCandidate.publication_id == publication.id)
    if search := search.strip():
        code = normalize(search)
        words = KnowledgeCandidate.search.bool_op("@@")(func.websearch_to_tsquery("portuguese", fold(search)))
        query = query.where(or_(KnowledgeCandidate.codes.contains([code]), words) if code else words)
    order = (KnowledgeCandidate.confidence, KnowledgeCandidate.label, KnowledgeCandidate.record_id)
    return (await session.scalars(query.order_by(*order).limit(limit).offset(offset))).all()
