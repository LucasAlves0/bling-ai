"""As conversas da própria pessoa. Nenhuma rota daqui recebe de quem elas são: isso vem da sessão."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field, StringConstraints

from app.assistant import conversations as store
from app.assistant.conversations import Answer, BadCursor, Conflict, Kind, NotFound, State, Summary
from app.routers.guard import AccessRefused, Reason, database_of
from app.routers.team import Done, identity_of

router = APIRouter(prefix="/conversas", tags=["conversas"])

Title = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80, pattern=r"^[^\x00-\x1f]*$")
]

STATES = {
    State.RUNNING: "escrevendo",
    State.DONE: "concluida",
    State.STOPPED: "parada",
    State.FAILED: "falhou",
    State.INTERRUPTED: "interrompida",
}
KINDS = {
    Kind.GENERAL: "geral",
    Kind.CLARIFY: "esclarecimento",
    Kind.LOOKUP: "consulta",
    Kind.REFUSED: "recusa",
}


class ConversationLine(BaseModel):
    id: UUID
    titulo: str | None
    ultima_em: datetime
    fixada: bool
    arquivada: bool


class Conversations(BaseModel):
    fixadas: list[ConversationLine] = Field(description="Só na primeira página, e nunca no arquivo.")
    recentes: list[ConversationLine]
    proximo: str | None = Field(description="Envie como `cursor` para as seguintes.")


class NewConversation(BaseModel):
    chave: UUID = Field(description="Escolhida pela página. Repetir o pedido devolve a mesma conversa.")


class Created(BaseModel):
    id: UUID


class AnswerView(BaseModel):
    id: UUID
    tentativa: int
    estado: str
    tipo: str | None
    texto: str | None
    detalhes: dict[str, Any] | None = Field(description="A consulta feita e seus critérios. Sem registros do Bling.")
    retida: bool = Field(description="A pessoa já não tem acesso ao que esta resposta traz.")
    falha: str | None
    avaliacao: int | None
    terminou_em: datetime | None


class TurnView(BaseModel):
    id: UUID
    numero: int
    pergunta: str
    perguntada_em: datetime
    resposta: AnswerView | None


class ConversationView(ConversationLine):
    perguntas: list[TurnView]
    anteriores: int | None = Field(description="Envie como `antes` para as perguntas mais antigas.")


class ConversationChange(BaseModel):
    titulo: Title | None = None
    fixada: bool | None = None
    arquivada: bool | None = None


@contextmanager
def conversation_refusals() -> Iterator[None]:
    try:
        yield
    except NotFound as exc:
        raise AccessRefused(404, Reason.CONFLICT, str(exc)) from None
    except Conflict as exc:
        raise AccessRefused(409, Reason.CONFLICT, str(exc)) from None
    except BadCursor:
        raise AccessRefused(422, Reason.REJECTED, "A lista mudou de lugar. Comece de novo.") from None


def _line(found: Summary) -> dict[str, Any]:
    return {
        "id": found.id,
        "titulo": found.title,
        "ultima_em": found.last_at,
        "fixada": found.pinned,
        "arquivada": found.archived,
    }


def answer_view(answer: Answer) -> AnswerView:
    return AnswerView(
        id=answer.id,
        tentativa=answer.attempt,
        estado=STATES[answer.state],
        tipo=KINDS[answer.kind] if answer.kind else None,
        texto=answer.body,
        detalhes=answer.detail,
        retida=answer.withheld,
        falha=answer.failure,
        avaliacao=answer.rating,
        terminou_em=answer.ended_at,
    )


@router.get("")
async def list_conversations(
    request: Request,
    busca: Annotated[str, Query(max_length=100, pattern=r"^[^\x00-\x1f]*$")] = "",
    arquivadas: bool = False,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
) -> Conversations:
    """As conversas da pessoa nesta empresa, com as fixadas antes."""
    with conversation_refusals():
        found = await store.listing(
            database_of(request), identity_of(request), search=busca, archived=arquivadas, cursor=cursor
        )
    return Conversations(
        fixadas=[ConversationLine(**_line(one)) for one in found.pinned],
        recentes=[ConversationLine(**_line(one)) for one in found.recent],
        proximo=found.cursor,
    )


@router.post("")
async def create_conversation(wanted: NewConversation, request: Request) -> Created:
    """Uma conversa vazia. Ela só entra na lista depois da primeira pergunta."""
    with conversation_refusals():
        return Created(id=await store.create(database_of(request), identity_of(request), wanted.chave))


@router.get("/{id_conversa}")
async def open_conversation(
    id_conversa: UUID, request: Request, antes: Annotated[int | None, Query(ge=1, le=100_000)] = None
) -> ConversationView:
    with conversation_refusals():
        found = await store.opened(database_of(request), identity_of(request), id_conversa, antes)
    return ConversationView(
        **_line(found.summary),
        anteriores=found.before,
        perguntas=[
            TurnView(
                id=turn.id,
                numero=turn.number,
                pergunta=turn.question,
                perguntada_em=turn.asked_at,
                resposta=answer_view(turn.answer) if turn.answer else None,
            )
            for turn in found.turns
        ],
    )


@router.post("/{id_conversa}")
async def change_conversation(id_conversa: UUID, wanted: ConversationChange, request: Request) -> ConversationLine:
    """Muda o título, fixa ou arquiva. Só o que vier no pedido."""
    with conversation_refusals():
        found = await store.change(
            database_of(request),
            identity_of(request),
            id_conversa,
            title=wanted.titulo,
            pinned=wanted.fixada,
            archived=wanted.arquivada,
        )
    return ConversationLine(**_line(found))


@router.post("/{id_conversa}/exclusao")
async def erase_conversation(id_conversa: UUID, request: Request) -> Done:
    """Apaga a conversa com tudo o que há nela. Não há como desfazer."""
    await store.erase(database_of(request), identity_of(request), id_conversa)
    return Done()
