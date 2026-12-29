"""As conversas da própria pessoa. Nenhuma rota daqui recebe de quem elas são: isso vem da sessão."""

from collections.abc import AsyncIterator, Callable, Iterable, Iterator
from contextlib import aclosing, contextmanager
from dataclasses import replace
from datetime import datetime
from typing import Annotated, Any, Literal, Protocol
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field, StringConstraints

from app.access.context import Identity, company_transaction
from app.access.permissions import AccessDenied, Permission
from app.assistant import conversations as store
from app.assistant.conversations import Answer, BadCursor, Begun, Conflict, Kind, NotFound, State, Summary, Turn
from app.assistant.streaming import AnswerFailed, EventStream, Failure, Kept, Place, Written, answer_events
from app.attachments.files import MAX_PER_QUESTION
from app.knowledge.contract import Channel
from app.knowledge.published import current
from app.routers.guard import AccessRefused, CompanyUse, Reason, company_use, database_of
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


ModelChoice = Annotated[
    Annotated[str, StringConstraints(pattern=r"^[a-z0-9.-]{1,60}$")] | None,
    Field(description="Um dos `GET /assistente/modelos`. null é o modo automático."),
]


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
    resposta: AnswerView | None = Field(description="A versão que vale, ou a última tentativa, se nenhuma terminou.")
    versoes: list[int] = Field(description="As tentativas que terminaram. Nenhuma é apagada por outra.")
    pendente: AnswerView | None = Field(description="Uma versão mais nova, em andamento ou que não terminou.")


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


InForce = Callable[[str], bool]
CHANGED_BASE = (
    "A base técnica mudou depois desta resposta, e ela pode não valer mais. Pergunte de novo antes de usá-la."
)


async def _in_force(request: Request, turns: Iterable[Turn]) -> InForce:
    """Só pergunta ao banco se alguma resposta usou a base."""
    if not any("base" in (turn.answer.detail or {}) for turn in turns if turn.answer):
        return lambda _: True
    async with company_transaction(database_of(request), identity_of(request)) as operation:
        standing = await current(operation.session, Channel.VERIFIED)
    return lambda base: standing is not None and base == str(standing.id)


def turn_view(turn: Turn, holds: InForce = lambda _: True) -> TurnView:
    return TurnView(
        id=turn.id,
        numero=turn.number,
        pergunta=turn.question,
        perguntada_em=turn.asked_at,
        resposta=answer_view(turn.answer, holds) if turn.answer else None,
        versoes=list(turn.versions),
        pendente=answer_view(turn.pending) if turn.pending else None,
    )


def _line(found: Summary) -> dict[str, Any]:
    return {
        "id": found.id,
        "titulo": found.title,
        "ultima_em": found.last_at,
        "fixada": found.pinned,
        "arquivada": found.archived,
    }


def _sources(detail: dict[str, Any] | None, holds: InForce) -> dict[str, Any] | None:
    """O que a página mostra. Os critérios guardados para continuar a conversa são da aplicação."""
    shown = {name: value for name, value in (detail or {}).items() if name not in ("consulta", "base")}
    if detail and "base" in detail and not holds(detail["base"]):
        shown["avisos"] = [CHANGED_BASE, *shown.get("avisos", [])]
    return shown or None


def answer_view(answer: Answer, holds: InForce = lambda _: True) -> AnswerView:
    """`holds` diz se a publicação da base técnica que uma resposta usou ainda está em vigor."""
    return AnswerView(
        id=answer.id,
        tentativa=answer.attempt,
        estado=STATES[answer.state],
        tipo=KINDS[answer.kind] if answer.kind else None,
        texto=answer.body,
        detalhes=_sources(answer.detail, holds),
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
    holds = await _in_force(request, found.turns)
    return ConversationView(
        **_line(found.summary),
        anteriores=found.before,
        perguntas=[turn_view(turn, holds) for turn in found.turns],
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


class Assistant(Protocol):
    """Quem escreve as respostas. Sem um, as conversas ficam desligadas."""

    simulated: bool
    providers: frozenset[str]
    resting: frozenset[str]

    async def check(self, use: CompanyUse, who: Identity, choice: str | None) -> None:
        """Levanta `AnswerFailed` se já se sabe que nenhum modelo pode responder."""
        ...

    def write(self, use: CompanyUse, who: Identity, begun: Begun) -> AsyncIterator[Written]: ...


class NewQuestion(BaseModel):
    chave: UUID = Field(description="Escolhida pela página. O mesmo pedido nunca vira duas perguntas.")
    mensagem: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    modelo: ModelChoice = None
    anexos: Annotated[list[UUID], Field(max_length=MAX_PER_QUESTION)] = Field(
        [], description="Arquivos desta conversa, já analisados. Cada um vai com uma só pergunta."
    )


class NewAttempt(BaseModel):
    tentativa: Annotated[int, Field(ge=1, le=1000)] = Field(
        description="A mais nova que a página conhece. A nova é a seguinte."
    )
    modelo: ModelChoice = None
    outra_versao: bool = Field(False, description="A pessoa pediu outra versão de uma resposta que terminou.")


class Version(BaseModel):
    tentativa: Annotated[int, Field(ge=1, le=1000)] = Field(description="Uma das `versoes` da pergunta.")


class Rating(BaseModel):
    valor: Literal[-1, 1] | None


def assistant_of(request: Request) -> Assistant:
    assistant: Assistant | None = request.app.state.assistant
    if assistant is None:
        raise AccessRefused(503, Reason.UNAVAILABLE, "O assistente com conversas ainda não está ativado.")
    return assistant


async def ready(request: Request, choice: str | None) -> Assistant:
    """O assistente, se ele puder responder agora. Conferido antes de guardar qualquer coisa."""
    assistant = assistant_of(request)
    try:
        await assistant.check(company_use(request), identity_of(request), choice)
    except AnswerFailed as failed:
        raise AccessRefused(409, Reason.CONFLICT, failed.shown) from None
    return assistant


async def _explained(written: AsyncIterator[Written]) -> AsyncIterator[Written]:
    """Uma recusa da consulta já tem a frase dela. O fim da sessão, quem conta é a própria transmissão."""
    async with aclosing(written):
        try:
            async for part in written:
                yield part
        except AccessRefused as refused:
            if refused.status_code == 401:
                raise AccessDenied from None
            raise AnswerFailed(Failure.LOOKUP, refused.detail) from None


def _view(answer: Answer) -> dict[str, Any]:
    return answer_view(answer).model_dump(mode="json")


def answer_stream(
    request: Request,
    assistant: Assistant,
    begun: Begun,
    place: Place | None = None,
    view: Callable[[Answer], dict[str, Any]] = _view,
) -> EventStream:
    use, who = company_use(request), identity_of(request)

    async def allowed() -> None:
        await use.require(Permission.USE_CHAT)

    return EventStream(
        answer_events(
            place or Kept(use.database, who, begun),
            begun,
            lambda: _explained(assistant.write(use, who, begun)),
            allowed,
            view,
        )
    )


@router.post("/{id_conversa}/perguntas", response_class=EventStream)
async def ask(id_conversa: UUID, asked: NewQuestion, request: Request) -> EventStream:
    """Guarda a pergunta e transmite a resposta: `inicio`, `texto` e `dados`, e sempre um `fim`.

    Se a transmissão cair antes do `fim`, releia a conversa: ela diz o que ficou guardado. Nada é gerado de novo.
    """
    assistant = await ready(request, asked.modelo)
    with conversation_refusals():
        begun = await store.ask(
            database_of(request),
            identity_of(request),
            id_conversa,
            asked.chave,
            asked.mensagem,
            attachments=asked.anexos,
        )
    return answer_stream(request, assistant, replace(begun, choice=asked.modelo))


@router.post("/{id_conversa}/perguntas/{id_pergunta}/tentativa", response_class=EventStream)
async def try_again(id_conversa: UUID, id_pergunta: UUID, wanted: NewAttempt, request: Request) -> EventStream:
    """Outra tentativa da última pergunta: depois de uma falha, ou outra versão, se a pessoa pedir."""
    assistant = await ready(request, wanted.modelo)
    with conversation_refusals():
        begun = await store.retry(
            database_of(request),
            identity_of(request),
            id_conversa,
            id_pergunta,
            wanted.tentativa,
            another=wanted.outra_versao,
        )
    return answer_stream(request, assistant, replace(begun, choice=wanted.modelo))


@router.post("/{id_conversa}/perguntas/{id_pergunta}/versao")
async def choose_version(id_conversa: UUID, id_pergunta: UUID, wanted: Version, request: Request) -> TurnView:
    """Mostra outra versão pronta. É ela que a próxima pergunta continua, com o acesso conferido de novo."""
    with conversation_refusals():
        return turn_view(
            await store.show_version(
                database_of(request), identity_of(request), id_conversa, id_pergunta, wanted.tentativa
            )
        )


@router.post("/respostas/{id_resposta}/parada")
async def stop(id_resposta: UUID, request: Request) -> Done:
    """Para a resposta que está sendo escrita. Se ela terminou antes, vale a que terminou."""
    await store.close(database_of(request), identity_of(request), id_resposta, State.STOPPED)
    return Done()


@router.post("/respostas/{id_resposta}/avaliacao")
async def rate(id_resposta: UUID, wanted: Rating, request: Request) -> Done:
    with conversation_refusals():
        await store.rate(database_of(request), identity_of(request), id_resposta, wanted.valor)
    return Done()
