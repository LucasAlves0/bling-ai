"""A publicação fictícia do contrato em memória, com as mesmas consultas da base no banco."""

import json
from collections.abc import Collection
from copy import deepcopy
from pathlib import Path
from uuid import UUID

from app.assistant.phrases import fold
from app.knowledge.contract import Snapshot, normalize
from app.knowledge.index import entries
from app.knowledge.lookup import NEAR, Record

FIXTURES = Path(__file__).parent / "knowledge_contract"


def published(name: str = "first") -> dict:
    root = FIXTURES / name
    current = (root / "CURRENT").read_text("ascii").strip()
    return json.loads((root / "snapshots" / current / "snapshot.json").read_text(encoding="utf-8"))


class MemoryShelf:
    def __init__(self, data: dict | None = None) -> None:
        rows = list(entries(Snapshot.model_validate_json(json.dumps(data or published()))))
        self.records = [Record(e.record_id, e.kind, e.brand, e.category, e.title, deepcopy(e.body)) for e, _ in rows]
        self.words = {e.record_id: e.words for e, _ in rows}
        self.refs = {e.record_id: set(e.refs) for e, _ in rows}
        self.codes = [code for _, codes in rows for code in codes]

    async def by_code(self, code: str, kinds: Collection[str]) -> list[Record]:
        found = {one.record_id for one in self.codes if one.code == normalize(code) and one.kind in kinds}
        return sorted((one for one in self.records if one.id in found), key=lambda one: (one.brand, one.title))

    async def near(self, code: str, kinds: Collection[str]) -> list[str]:
        wanted, start = normalize(code), normalize(code).lstrip("0")
        like = {one.code for one in self.codes if one.kind in kinds and one.code.lstrip("0").startswith(start)}
        return sorted(like - {wanted}, key=lambda one: (len(one), one))[:NEAR] if len(start) >= 4 else []

    async def by_words(self, words: str, kinds: Collection[str], limit: int, offset: int = 0) -> list[Record]:
        wanted = fold(words).split()
        found = [one for one in self.records if one.kind in kinds and all(w in self.words[one.id] for w in wanted)]
        return found[offset : offset + limit]

    async def about(self, records: Collection[UUID], kinds: Collection[str]) -> list[Record]:
        return [one for one in self.records if one.kind in kinds and self.refs[one.id] & set(records)]

    async def get(self, records: Collection[UUID]) -> list[Record]:
        return [one for one in self.records if one.id in set(records)]

    async def brands(self) -> frozenset[str]:
        return frozenset(one.brand for one in self.records if one.brand)
