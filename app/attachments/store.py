"""Os anexos da própria pessoa. Como nas conversas, nenhuma função daqui recebe de quem eles são."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sqlalchemy import delete, select, text

from app.access.context import Identity, company_transaction
from app.attachments.files import FileKind
from app.database.engine import Database
from app.database.models import Attachment as Row
from app.database.models import AttachmentContent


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
    "key_reused": "Este envio já foi usado por outro arquivo. Escolha o arquivo de novo.",
}


class NotFound(Exception):
    """Não existe, foi apagado ou é de outra pessoa. A resposta é a mesma."""


class Refused(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(REFUSALS[code])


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


def _read(row: Row) -> Attachment:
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
        return tuple(map(_read, rows))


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
