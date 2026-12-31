"""A biblioteca da loja: quem cuida da curadoria põe um documento, e a equipe o acha pelo trecho.

A busca junta três jeitos de achar: o código exato, as palavras em português e, se houver um modelo neste computador, o
significado. Os três só apontam um trecho. Se uma peça serve, quem diz é a base verificada (app/knowledge/answers.py), e
nunca um trecho parecido. Desenho em docs/KNOWLEDGE_BASE.md.
"""

import asyncio
import hashlib
import json
import logging
import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Integer, Select, and_, case, cast, func, literal, or_, select, text, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.actions import Action
from app.access.audit import Subject
from app.access.context import Identity, company_transaction
from app.access.permissions import Permission
from app.access.team import TeamChanged, TeamRefused, administering
from app.assistant.phrases import fold
from app.database.engine import Database
from app.database.errors import DatabaseFailure
from app.database.models import LibraryDocument, LibraryPassage, LibraryVersion, Unit, User
from app.knowledge.contract import normalize
from app.knowledge.embeddings import Embedder, NoMeaning, closest
from app.knowledge.index import CATEGORIES, category, named
from app.knowledge.passages import MAX_PASSAGES, MAX_TEXT, Passage, Wanted, clean, query, split

logger = logging.getLogger("uvicorn.error")

SHOWN = 3  # trechos em uma resposta do chat
PAGE = 50
_BEST = 20  # de cada jeito de procurar, antes de juntar
_MOST_VECTORS = 4000  # trechos comparados por significado em uma pergunta
_FUSION = 60  # a constante usual da soma das posições: o primeiro lugar não vale o dobro do segundo
_LOCAL = ZoneInfo("America/Sao_Paulo")
CHANGED = "Este documento mudou depois que a página o carregou. Confira a versão atual e tente de novo."


class Kind(StrEnum):
    MANUAL = "manual"
    PROCEDURE = "procedure"
    REFERENCE = "reference"


class Rights(StrEnum):
    OWN = "own"
    AUTHORIZED = "authorized"
    PUBLIC = "public"
    UNKNOWN = "unknown"


class Audience(StrEnum):
    TEAM = "team"
    CURATORS = "curators"


KINDS = {Kind.MANUAL: "Manual", Kind.PROCEDURE: "Procedimento da loja", Kind.REFERENCE: "Documento de referência"}
RIGHTS = {
    Rights.OWN: "A loja escreveu",
    Rights.AUTHORIZED: "O dono autorizou este uso",
    Rights.PUBLIC: "A licença permite este uso",
    Rights.UNKNOWN: "Não sei",
}
REFUSALS = {
    "ameaca": "A análise encontrou uma ameaça.",
    "nao_conferido": "A análise não conseguiu ler o arquivo inteiro. Divida-o ou exporte-o de novo.",
    "protegido": "O PDF tem senha.",
    "conteudo_ativo": "O PDF tem partes que executam algo. Exporte-o de novo, só com o texto.",
    "paginas": "O PDF tem mais de 50 páginas. Divida-o.",
    "dimensoes": "O arquivo é grande demais para abrir.",
    "invalido": "O arquivo não pôde ser lido.",
    "sem_texto": "O PDF só tem imagens. Envie uma versão com texto.",
    "longo": "O PDF tem texto demais: o limite é de 100 mil letras. Divida-o, para nenhuma parte ficar de fora.",
    "ilegivel": "Uma página do PDF não pôde ser lida, e o documento ficaria incompleto. Exporte-o de novo.",
    "trocada": "Outra versão chegou antes de a análise terminar.",
    "retirada": "O documento foi retirado.",
}


def today(now: datetime | None = None) -> date:
    return (now or datetime.now(UTC)).astimezone(_LOCAL).date()


# --- pôr, trocar e retirar ----------------------------------------------------------------------------


@dataclass(frozen=True)
class About:
    """O que quem importa disse do documento."""

    kind: Kind
    title: str
    origin: str
    rights: Rights
    audience: Audience = Audience.TEAM
    category: str | None = None
    brand: str | None = None
    models: tuple[str, ...] = ()
    unit: uuid.UUID | None = None
    edition: str | None = None
    valid_until: date | None = None
    file_name: str | None = None


def words_of(passage: Passage, title: str, kind: str | None, brand: str | None, models: Sequence[str]) -> str:
    """O que a busca vê: o trecho e o que se sabe do documento inteiro, já sem acentos."""
    about = [title, passage.section, category(kind) if kind else None, named(brand) if brand else None, *models]
    return fold("\n".join([*filter(None, about), passage.body]))


def stored(passages: Sequence[Passage], title: str, kind: str | None, brand: str | None, models: Sequence[str]) -> str:
    """Os trechos na forma que `put_library_passages` lê."""
    return json.dumps(
        [
            {
                "place": place, "page": one.page, "section": one.section, "body": one.body, "codes": one.codes,
                "words": words_of(one, title, kind, brand, models),
            }
            for place, one in enumerate(passages)
        ]
    )  # fmt: skip


def _slug(brand: str | None) -> str | None:
    return "-".join(fold(brand).replace("-", " ").split()) or None if brand else None


def _checked(about: About) -> dict[str, Any]:
    if about.category is not None and about.category not in CATEGORIES:
        raise TeamRefused("Escolha o aparelho na lista.")
    title, origin = (" ".join(clean(one).split()) for one in (about.title, about.origin))
    if len(title) < 3:
        raise TeamRefused("Escreva o título do documento.")
    if not origin:
        raise TeamRefused("Diga de onde o documento veio.")
    if about.valid_until and about.valid_until < today():
        raise TeamRefused("A validade já passou.")
    models = [code for one in about.models if (code := normalize(one))]
    if len(models) > 100 or any(len(one) > 60 for one in models):
        raise TeamRefused("Informe até 100 modelos, com até 60 letras cada um.")
    return {
        "kind": about.kind.value, "title": title, "category": about.category, "brand": _slug(about.brand),
        "models": list(dict.fromkeys(models)), "unit_id": about.unit and str(about.unit),
        "audience": about.audience.value, "edition": about.edition and " ".join(clean(about.edition).split()) or None,
        "origin": origin, "rights": about.rights.value,
        "valid_until": about.valid_until and about.valid_until.isoformat(), "file_name": about.file_name,
    }  # fmt: skip


def read_text(content: bytes) -> str:
    """Um texto simples ou Markdown. O que não for texto é recusado aqui, sem abrir nada."""
    try:
        found = clean(content.decode("utf-8-sig"))
    except UnicodeDecodeError:
        raise TeamRefused("Envie um PDF, ou um texto (.txt ou .md) salvo em UTF-8.") from None
    if b"\0" in content or not found.strip():
        raise TeamRefused("O arquivo não tem texto.")
    if len(found) > MAX_TEXT:
        raise TeamRefused("O texto tem mais de 400 mil letras. Divida-o em partes.")
    return found


@dataclass(frozen=True)
class Kept:
    id: uuid.UUID
    number: int
    waiting: bool  # um PDF ainda em análise: a versão anterior, se houver, continua valendo


async def keep(
    database: Database, who: Identity, about: About, content: bytes, *, pdf: bool,
    replaces: tuple[uuid.UUID, int] | None = None, everyone: bool = False,
) -> Kept:  # fmt: skip
    """Põe um documento ou outra versão dele. `replaces` traz a última versão que a tela mostrava.

    `everyone`: a pessoa disse que um documento de uma unidade passa a ser de todas. Isso nunca é deduzido.
    """
    header = _checked(about) | {"media": "pdf" if pdf else "text", "sha256": hashlib.sha256(content).hexdigest()}
    passages = None
    if not pdf:
        found = await asyncio.to_thread(split, [read_text(content)], numbered=False)
        if not found:
            raise TeamRefused("O arquivo não tem texto.")
        if len(found) > MAX_PASSAGES:
            raise TeamRefused("O documento é longo demais. Divida-o em partes.")
        passages = stored(found, header["title"], header["category"], header["brand"], header["models"])
    document, seen = replaces or (None, None)
    subject = Subject(document)
    action = Action.LIBRARY_REPLACED if document else Action.LIBRARY_ADDED
    try:
        async with administering(database, who, action, subject, Permission.CURATE) as operation:
            if about.unit is not None and not await operation.session.scalar(
                select(Unit.id).where(
                    Unit.id == about.unit, Unit.company_id == who.company_id, Unit.deactivated_at.is_(None)
                )
            ):
                raise TeamRefused("Escolha uma unidade ativa.")
            if replaces and about.unit is None and not everyone and await _of_one_unit(operation.session, replaces):
                raise TeamRefused("Este documento é só de uma unidade. Escolha a unidade, ou “Todas”.")
            made = (
                await operation.session.execute(
                    text(
                        "SELECT * FROM add_library_version(:document, :seen, CAST(:header AS jsonb), "
                        "CAST(:passages AS jsonb), :content)"
                    ),
                    {
                        "document": document, "seen": seen, "header": json.dumps(header), "passages": passages,
                        "content": content if pdf else None,
                    },
                )
            ).one()  # fmt: skip
            if made.outcome == "changed":
                raise TeamChanged(CHANGED)
            if made.outcome == "too_many":
                raise TeamRefused("A biblioteca chegou ao limite de 500 documentos. Retire os que não usa mais.")
            subject.id = made.made
    except DatabaseFailure as exc:
        if exc.sqlstate == "54000":
            raise TeamRefused("Há arquivos demais em análise. Espere alguns terminarem.") from None
        raise
    return Kept(made.made, made.number, made.outcome == "waiting")


async def _of_one_unit(session: AsyncSession, version: tuple[uuid.UUID, int]) -> bool:
    of = select(LibraryVersion.unit_id).where(tuple_(LibraryVersion.document_id, LibraryVersion.number) == version)
    return await session.scalar(of) is not None


async def withdraw(database: Database, who: Identity, document: uuid.UUID, seen: int) -> None:
    """Apaga os trechos e os vetores. Do documento fica só o cabeçalho de cada versão, para a história."""
    async with administering(database, who, Action.LIBRARY_WITHDRAWN, document, Permission.CURATE) as operation:
        call = text("SELECT withdraw_library_document(:id, :seen)")
        if not await operation.session.scalar(call, {"id": document, "seen": seen}):
            raise TeamChanged(CHANGED)


# --- ver -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Shelved:
    """Um documento na lista. `now` é a versão que vale; `last`, a última que chegou."""

    row: LibraryDocument
    last: LibraryVersion
    now: LibraryVersion | None
    unit: str | None  # o nome


def _in_force(day: date) -> Any:
    return or_(LibraryVersion.valid_until.is_(None), LibraryVersion.valid_until >= day)


@dataclass(frozen=True)
class Listed:
    documents: tuple[Shelved, ...]
    more: bool
    curates: bool
    units: tuple[tuple[uuid.UUID, str], ...]  # as que podem ser donas de um documento, para quem o envia


async def listing(database: Database, who: Identity, *, withdrawn: bool = False, page: int = 1) -> Listed:
    """Quem cuida da curadoria vê também o que espera análise, venceu ou foi recusado. O banco impõe o mesmo."""
    day = today()
    async with company_transaction(database, who) as operation:
        curates = operation.access.allows(Permission.CURATE)
        document, version = LibraryDocument, LibraryVersion
        shown = document.latest if curates else document.current
        rows = (
            await operation.session.execute(
                select(document, version, Unit.name)
                .join(version, and_(version.document_id == document.id, version.number == shown))
                .outerjoin(Unit, Unit.id == version.unit_id)
                .where(
                    document.company_id == who.company_id,
                    document.withdrawn_at.is_not(None) if withdrawn and curates else document.withdrawn_at.is_(None),
                    *([] if curates else [_in_force(day)]),
                )
                .order_by(func.lower(version.title), document.id)
                .limit(PAGE + 1)
                .offset((page - 1) * PAGE)
            )
        ).all()
        older = {row.id: row.current for row, last, _ in rows[:PAGE] if row.current not in (None, last.number)}
        standing = {}
        if older:
            found = await operation.session.scalars(
                select(version).where(tuple_(version.document_id, version.number).in_(list(older.items())))
            )
            standing = {one.document_id: one for one in found}
        units = (
            await operation.session.execute(
                select(Unit.id, Unit.name)
                .where(Unit.company_id == who.company_id, Unit.deactivated_at.is_(None))
                .order_by(func.lower(Unit.name))
            )
            if curates
            else ()
        )
        return Listed(
            tuple(
                Shelved(row, last, last if row.current == last.number else standing.get(row.id), unit)
                for row, last, unit in rows[:PAGE]
            ),
            len(rows) > PAGE,
            curates,
            tuple((value, name) for value, name in units),
        )


@dataclass(frozen=True)
class Opened:
    shelved: Shelved
    versions: tuple[tuple[LibraryVersion, str | None], ...]  # da mais nova para a mais antiga, com quem a pôs
    passages: tuple[LibraryPassage, ...]
    more: bool
    silent: tuple[int, ...] = ()  # as páginas do PDF em uso de onde não saiu nenhum texto


async def opened(database: Database, who: Identity, document: uuid.UUID, page: int = 1) -> Opened | None:
    async with company_transaction(database, who) as operation:
        session = operation.session
        row = await session.scalar(
            select(LibraryDocument).where(LibraryDocument.id == document, LibraryDocument.company_id == who.company_id)
        )
        if row is None:
            return None
        versions = (
            await session.execute(
                select(LibraryVersion, User.name)
                .outerjoin(User, User.id == LibraryVersion.created_by)
                .where(LibraryVersion.document_id == document)
                .where(*([] if operation.access.allows(Permission.CURATE) else [_in_force(today())]))
                .order_by(LibraryVersion.number.desc())
                .limit(PAGE)
            )
        ).all()
        if not versions:  # existe, e esta pessoa não o alcança
            return None
        passages = (
            await session.scalars(
                select(LibraryPassage)
                .where(LibraryPassage.document_id == document)
                .order_by(LibraryPassage.place)
                .limit(PAGE + 1)
                .offset((page - 1) * PAGE)
            )
        ).all()
        last = versions[0][0]
        now = next((one for one, _ in versions if one.number == row.current), None)
        unit = await session.scalar(select(Unit.name).where(Unit.id == last.unit_id)) if last.unit_id else None
        read = select(LibraryPassage.page).where(LibraryPassage.document_id == document).distinct()
        pages = await session.scalar(  # a versão em uso pode estar além das que a lista mostra
            select(LibraryVersion.pages).where(
                LibraryVersion.document_id == document, LibraryVersion.number == row.current
            )
        )
        silent = set(range(1, pages + 1)) - set(await session.scalars(read)) if pages else ()
    return Opened(
        Shelved(row, last, now, unit), tuple(tuple(one) for one in versions), tuple(passages[:PAGE]),
        len(passages) > PAGE, tuple(sorted(silent)),
    )  # fmt: skip


# --- procurar ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Only:
    """Os filtros. Um documento sem marca ou sem aparelho fala de todos, e continua na busca."""

    kind: Kind | None = None
    category: str | None = None
    brand: str | None = None


@dataclass(frozen=True)
class Hit:
    passage: uuid.UUID
    document: uuid.UUID
    number: int
    kind: Kind
    title: str
    edition: str | None
    page: int | None
    section: str | None
    body: str
    unit: uuid.UUID | None = None  # a única que o alcança
    exact: bool = False  # traz um código que a pessoa escreveu
    similar: bool = False  # veio só do significado: nenhuma busca por palavras o achou

    @property
    def where(self) -> str:
        """A referência, como a pessoa a confere."""
        parts = [f"{KINDS[self.kind]}: {self.title}", self.edition and f"edição {self.edition}"]
        parts += [f"versão {self.number}", self.page and f"página {self.page}"]
        parts.append(self.section and f"seção “{self.section}”")
        return ", ".join(filter(None, parts))


def _usable(day: date) -> tuple[Any, ...]:
    """O que pode responder a alguém: vale hoje, é para a equipe, com um direito conhecido e na unidade da pessoa."""
    version = LibraryVersion
    return (
        LibraryDocument.withdrawn_at.is_(None),
        LibraryDocument.current == version.number,
        version.state == "ready",
        version.audience == Audience.TEAM.value,
        version.rights != Rights.UNKNOWN.value,
        _in_force(day),
        or_(version.unit_id.is_(None), func.actor_reaches_unit(version.unit_id)),
    )


def _within(only: Only) -> list[Any]:
    version, rules = LibraryVersion, []
    if only.kind:
        rules.append(version.kind == only.kind.value)
    if only.category:
        rules.append(or_(version.category.is_(None), version.category == only.category))
    if only.brand:
        rules.append(or_(version.brand.is_(None), version.brand == only.brand))
    return rules


def _of(company: uuid.UUID, day: date, only: Only, *columns: Any) -> Select[Any]:
    passage, version = LibraryPassage, LibraryVersion
    return (
        select(*columns)
        .select_from(passage)
        .join(version, and_(version.document_id == passage.document_id, version.number == passage.number))
        .join(LibraryDocument, LibraryDocument.id == passage.document_id)
        .where(passage.company_id == company, *_usable(day), *_within(only))
    )


async def _by_words(session: AsyncSession, company: uuid.UUID, day: date, only: Only, asked: Wanted) -> list[uuid.UUID]:
    """Primeiro os trechos que falam de mais assuntos da pergunta. Um que fale de poucos fica de fora."""
    passage = LibraryPassage
    queries = [func.websearch_to_tsquery("portuguese", query(group)) for group in asked.groups]
    # Uma palavra que o dicionário ignora não separa um trecho do outro: conta como achada em todos.
    covered = sum(
        (cast(or_(func.numnode(one) == 0, passage.search.bool_op("@@")(one)), Integer) for one in queries),
        literal(0),
    )
    whole = func.websearch_to_tsquery("portuguese", " or ".join(query(group) for group in asked.groups))
    rules = [passage.search.bool_op("@@")(whole), covered >= asked.needed] if queries else []
    if asked.codes:
        rules.append(_has_code(asked))
    rank = func.ts_rank_cd(passage.search, whole, 1) if queries else literal(0)
    order = (covered.desc(), rank.desc(), passage.document_id, passage.place) if queries else (
        case((passage.codes.overlap(list(asked.codes)), 0), else_=1), passage.document_id, passage.place
    )  # fmt: skip
    return list(await session.scalars(_of(company, day, only, passage.id).where(*rules).order_by(*order).limit(_BEST)))


def _has_code(asked: Wanted) -> Any:
    codes = list(asked.codes)
    return or_(LibraryPassage.codes.overlap(codes), LibraryVersion.models.overlap(codes))


async def _by_meaning(
    session: AsyncSession, company: uuid.UUID, day: date, only: Only, asked: Wanted, vector: bytes, embedder: Embedder
) -> list[uuid.UUID]:
    passage = LibraryPassage
    found = _of(company, day, only, passage.id, passage.vector).where(passage.vector_model == embedder.name)
    if asked.codes:  # um trecho parecido sobre outro modelo é justamente o que não pode aparecer
        found = found.where(_has_code(asked))
    rows = [tuple(row) for row in await session.execute(found.order_by(passage.id).limit(_MOST_VECTORS))]
    near = await asyncio.to_thread(closest, vector, rows, embedder.cut, _BEST)
    return [key for key, _ in near]


def fused(*ranked: Sequence[uuid.UUID]) -> list[uuid.UUID]:
    """As listas em uma só, pela posição em cada uma. As notas de buscas diferentes não se comparam."""
    scores: dict[uuid.UUID, float] = {}
    for one in ranked:
        for place, key in enumerate(one, 1):
            scores[key] = scores.get(key, 0.0) + 1 / (_FUSION + place)
    return sorted(scores, key=lambda key: -scores[key])


async def meaning_of(asked: Wanted, embedder: Embedder | None) -> bytes | None:
    """Antes de abrir a transação: um modelo lento não pode segurar uma conexão com o banco."""
    if embedder is None or not asked.text or not (asked.groups or asked.codes):
        return None
    try:
        (vector,) = await embedder.embed([asked.text], asking=True)
    except NoMeaning:
        return None
    return vector


async def find(
    session: AsyncSession, company: uuid.UUID, asked: Wanted, only: Only = Only(), *, day: date | None = None,
    most: int = SHOWN, embedder: Embedder | None = None, vector: bytes | None = None,
) -> list[Hit]:  # fmt: skip
    """Os melhores trechos que podem responder a quem pergunta, ou nenhum. A sessão já é a da empresa dela."""
    if not asked.groups and not asked.codes:
        return []
    day = day or today()
    lexical = await _by_words(session, company, day, only, asked)
    near = await _by_meaning(session, company, day, only, asked, vector, embedder) if vector and embedder else []
    if not (best := fused(lexical, near)[:most]):
        return []
    passage, version = LibraryPassage, LibraryVersion
    rows = await session.execute(
        _of(
            company, day, only, passage.id, passage.document_id, version.number, version.kind, version.title,
            version.edition, passage.page, passage.section, passage.body, passage.codes, version.unit_id,
        ).where(passage.id.in_(best))
    )  # fmt: skip
    known, words = {}, set(lexical)
    for one in rows:
        exact = bool({*one.codes} & {*asked.codes})
        known[one.id] = Hit(
            one.id, one.document_id, one.number, Kind(one.kind), one.title, one.edition, one.page, one.section,
            one.body, one.unit_id, exact, one.id not in words,
        )  # fmt: skip
    return [known[key] for key in best if key in known]


@dataclass(frozen=True)
class Title:
    document: uuid.UUID
    number: int
    kind: Kind
    title: str
    edition: str | None
    unit: uuid.UUID | None = None


async def titles(
    session: AsyncSession, company: uuid.UUID, only: Only, *, day: date | None = None, most: int = 10
) -> tuple[list[Title], int]:
    """Os documentos que podem responder, e quantos são. Para quem pergunta o que existe, sem dizer sobre o quê."""
    version = LibraryVersion
    rules = (LibraryDocument.company_id == company, *_usable(day or today()), *_within(only))
    joined = and_(version.document_id == LibraryDocument.id, version.number == LibraryDocument.current)
    rows = await session.execute(
        select(version.document_id, version.number, version.kind, version.title, version.edition, version.unit_id)
        .join(LibraryDocument, joined)
        .where(*rules)
        .order_by(version.kind.desc(), func.lower(version.title), version.document_id)
        .limit(most)
    )
    count = await session.scalar(select(func.count()).select_from(version).join(LibraryDocument, joined).where(*rules))
    return [Title(one[0], one[1], Kind(one[2]), one[3], one[4], one[5]) for one in rows], count or 0


async def still(
    session: AsyncSession, company: uuid.UUID, used: Collection[tuple[uuid.UUID, int]], day: date | None = None
) -> bool:
    """Se cada versão citada ainda pode responder a esta pessoa. Trocada, vencida ou retirada, a resposta não sai."""
    if not used:
        return True
    version = LibraryVersion
    found = await session.scalar(
        select(func.count())
        .select_from(version)
        .join(LibraryDocument, LibraryDocument.id == version.document_id)
        .where(
            LibraryDocument.company_id == company,
            tuple_(version.document_id, version.number).in_(list(used)),
            *_usable(day or today()),
        )
    )
    return found == len(set(used))
