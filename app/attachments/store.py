"""Os anexos da própria pessoa. Como nas conversas, nenhuma função daqui recebe de quem eles são."""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sqlalchemy import and_, delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.context import Identity, company_transaction
from app.attachments.files import FileKind
from app.attachments.labels import Certainty, Field
from app.database.engine import Database
from app.database.models import Attachment as Row
from app.database.models import AttachmentContent, AttachmentField


class State(StrEnum):
    QUARANTINE = "quarantine"  # recebido; ninguém abriu ainda
    PROCESSING = "processing"
    READY = "ready"
    REJECTED = "rejected"


REFUSALS = {
    "size": "O arquivo está vazio ou passa de 10 MB.",
    "kind": "Só são aceitas fotos JPEG ou PNG e documentos PDF.",
    "many": "Esta pergunta já tem 5 arquivos. Tire um antes de enviar outro.",
    "rate": "Foram muitos envios em pouco tempo. Espere alguns minutos.",
    "person_quota": "Você chegou ao limite de 100 MB em arquivos. Apague conversas ou arquivos antigos.",
    "company_quota": "A empresa chegou ao limite de espaço para arquivos. Avise o proprietário.",
    "settled": "Os dados deste arquivo não podem mais ser mudados. Envie o arquivo de novo.",
    "key_reused": "Este envio já foi usado por outro arquivo. Escolha o arquivo de novo.",
}


class NotFound(Exception):
    """Não existe, foi apagado ou é de outra pessoa. A resposta é a mesma."""


class Refused(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(REFUSALS[code])


@dataclass(frozen=True)
class Reading:
    field: Field
    certainty: Certainty
    value: str | None
    snippet: str | None
    page: int | None
    method: str
    candidates: tuple[str, ...]
    confirmed: str | None
    answered: bool  # a pessoa já conferiu, mesmo que para dizer que não consta


@dataclass(frozen=True)
class Attachment:
    id: uuid.UUID
    conversation: uuid.UUID
    question: uuid.UUID | None  # None: ainda não foi enviado com uma pergunta
    name: str
    kind: FileKind
    size: int
    state: State
    reason: str | None
    pages: int | None
    created_at: datetime
    version: str  # o começo do SHA-256 do que foi enviado
    fields: tuple[Reading, ...] = ()  # só depois da análise


@dataclass(frozen=True)
class Source:
    """O que a pessoa confirmou em um arquivo da pergunta. É tudo o que sai dele para a conversa."""

    id: uuid.UUID
    values: dict[Field, str]


def _read(row: Row, fields: Sequence[AttachmentField] = ()) -> Attachment:
    return Attachment(
        row.id,
        row.conversation_id,
        row.question_id,
        row.name,
        FileKind(row.kind),
        row.size,
        State(row.state),
        row.reason,
        row.pages,
        row.created_at,
        row.sha256[:8],
        tuple(sorted(map(_reading, fields), key=lambda one: list(Field).index(one.field))),
    )


def _reading(row: AttachmentField) -> Reading:
    return Reading(
        Field(row.field),
        Certainty(row.certainty),
        row.value,
        row.snippet,
        row.page,
        row.method,
        tuple(row.candidates),
        row.confirmed,
        row.confirmed_at is not None,
    )


async def add(
    database: Database,
    who: Identity,
    conversation: uuid.UUID,
    key: uuid.UUID,
    name: str,
    kind: FileKind,
    content: bytes,
) -> Attachment:
    """Entra em quarentena. Repetir o envio com a mesma `key` devolve o mesmo anexo."""
    async with company_transaction(database, who) as operation:
        found = (
            await operation.session.execute(
                text("SELECT outcome, attachment FROM add_attachment(:key, :conversation, :name, :kind, :content)"),
                {"key": key, "conversation": conversation, "name": name, "kind": kind, "content": content},
            )
        ).one()
        if found.outcome == "not_found":
            raise NotFound
        if found.outcome not in ("added", "known"):
            raise Refused(found.outcome)
        return _read((await operation.session.scalars(select(Row).where(Row.id == found.attachment))).one())


async def of_conversation(database: Database, who: Identity, conversation: uuid.UUID) -> Sequence[Attachment]:
    async with company_transaction(database, who) as operation:
        rows = await operation.session.scalars(
            select(Row).where(Row.conversation_id == conversation).order_by(Row.created_at, Row.id)
        )
        return await _with_fields(operation.session, rows.all())


async def _with_fields(session: AsyncSession, rows: Sequence[Row]) -> tuple[Attachment, ...]:
    found = await session.scalars(
        select(AttachmentField).where(AttachmentField.attachment_id.in_([row.id for row in rows]))
    )
    fields: dict[uuid.UUID, list[AttachmentField]] = {}
    for one in found:
        fields.setdefault(one.attachment_id, []).append(one)
    return tuple(_read(row, fields.get(row.id, ())) for row in rows)


async def confirm(
    database: Database, who: Identity, attachment: uuid.UUID, values: Mapping[Field, str | None]
) -> Attachment:
    """O que a pessoa leu com os próprios olhos. None diz que o dado não consta.

    Depois de o arquivo ir com uma pergunta, os dados não mudam mais: a resposta foi dada com eles.
    """
    async with company_transaction(database, who) as operation:
        session = operation.session
        row = await session.scalar(select(Row).where(Row.id == attachment).with_for_update(of=Row, key_share=True))
        if row is None:
            raise NotFound
        if row.state != State.READY or row.question_id is not None:
            raise Refused("settled")
        for field, value in values.items():
            await session.execute(
                update(AttachmentField)
                .where(AttachmentField.attachment_id == attachment, AttachmentField.field == field)
                .values(confirmed=value, confirmed_at=func.clock_timestamp())
            )
        [found] = await _with_fields(session, [row])
        return found


async def confirmed_of(database: Database, who: Identity, question: uuid.UUID) -> tuple[Source, ...]:
    """O que pode ir para o assistente. Um arquivo sem nada confirmado vem vazio, para a resposta dizer isso."""
    query = (
        select(Row.id, AttachmentField.field, AttachmentField.confirmed)
        .outerjoin(
            AttachmentField,
            and_(AttachmentField.attachment_id == Row.id, AttachmentField.confirmed.is_not(None)),
        )
        .where(Row.question_id == question, Row.state == State.READY)
        .order_by(Row.created_at, Row.id)
    )
    async with company_transaction(database, who) as operation:
        rows = (await operation.session.execute(query)).all()
    found: dict[uuid.UUID, dict[Field, str]] = {}
    for attachment, field, value in rows:
        values = found.setdefault(attachment, {})
        if field is not None:
            values[Field(field)] = value
    return tuple(Source(attachment, values) for attachment, values in found.items())


async def content(database: Database, who: Identity, attachment: uuid.UUID) -> tuple[Attachment, bytes]:
    """Só o que já passou pela análise: antes disso o banco responde como se não existisse."""
    query = (
        select(Row, AttachmentContent.content)
        .join(AttachmentContent, AttachmentContent.attachment_id == Row.id)
        .where(Row.id == attachment, Row.state == State.READY)
    )
    async with company_transaction(database, who) as operation:
        found = (await operation.session.execute(query)).one_or_none()
    if found is None:
        raise NotFound
    return _read(found[0]), found[1]


async def erase(database: Database, who: Identity, attachment: uuid.UUID) -> None:
    """Some com os bytes e com tudo o que foi lido dele. Repetir não é erro."""
    async with company_transaction(database, who) as operation:
        await operation.session.execute(delete(Row).where(Row.id == attachment))
