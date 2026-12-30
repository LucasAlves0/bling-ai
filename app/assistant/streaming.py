"""A resposta enquanto é escrita: quem ainda pode recebê-la, até quando, e o que fica guardado no fim.

Nenhuma transação fica aberta enquanto o modelo ou o Bling respondem. A cada segundo, e sempre antes de guardar, o
banco diz de novo se a pessoa ainda pode, se ela pediu para parar e se a conversa ainda existe.
"""

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum, StrEnum
from typing import Any, Protocol

from starlette.responses import StreamingResponse
from starlette.types import Message, Send

from app.access.context import Identity
from app.access.permissions import AccessDenied
from app.assistant import conversations
from app.assistant.conversations import Answer, Begun, State, Whole
from app.database.engine import Database
from app.database.errors import DatabaseError

logger = logging.getLogger("uvicorn.error")

TICK_SECONDS = 1.0
SEND_SECONDS = 15.0  # um navegador que parou de ler não segura a resposta aberta
MAX_TEXT = 12_000


class Failure(StrEnum):
    """Por que uma resposta não terminou. A lista é fechada: nada do provedor chega ao banco ou à página."""

    TIMEOUT = "demorou"
    UNREACHABLE = "sem_contato"
    REFUSED = "recusado"  # chave, modelo ou configuração
    LIMITED = "limite"
    FORMAT = "formato"
    TOO_LONG = "longa_demais"
    LOOKUP = "consulta"  # o Bling não respondeu
    OFF = "desligado"  # o proprietário não ligou, ou desligou no meio
    NO_MODEL = "sem_modelo"
    BUDGET = "orcamento"  # a frase diz qual limite
    SOURCE = "arquivo"  # apagado enquanto a resposta era escrita
    INTERNAL = "interna"


SHOWN = {
    Failure.TIMEOUT: "A resposta demorou demais e foi encerrada. Tente de novo.",
    Failure.UNREACHABLE: "Não foi possível falar com o assistente. Tente de novo em instantes.",
    Failure.REFUSED: "O assistente está fora de serviço. Avise quem cuida do sistema.",
    Failure.LIMITED: "O limite de uso do assistente foi atingido. Tente mais tarde.",
    Failure.FORMAT: "O assistente respondeu de um jeito que não pôde ser usado. Tente de novo.",
    Failure.TOO_LONG: "A resposta ficou longa demais e foi descartada. Faça uma pergunta mais específica.",
    Failure.LOOKUP: "A consulta não pôde ser concluída agora. Tente de novo em instantes.",
    Failure.OFF: "O assistente está desligado nesta empresa. Quem o liga é o proprietário.",
    Failure.NO_MODEL: "Nenhum modelo aprovado está disponível agora. Avise o proprietário.",
    Failure.BUDGET: "Um limite de uso da empresa foi atingido. Avise o proprietário.",
    Failure.SOURCE: "Um arquivo desta pergunta foi apagado antes de a resposta terminar.",
    Failure.INTERNAL: "A resposta não pôde ser concluída. Tente de novo.",
}
_ENDED = {
    State.STOPPED: "Você parou esta resposta.",
    State.INTERRUPTED: "A resposta foi interrompida antes de terminar.",
}


class AnswerFailed(Exception):
    """`shown` substitui a frase do código quando há algo mais útil a dizer, sempre escrito pela aplicação."""

    def __init__(self, failure: Failure, shown: str | None = None) -> None:
        self.failure, self.shown = failure, shown or SHOWN[failure]
        super().__init__(failure)


@dataclass(frozen=True)
class Piece:
    text: str


@dataclass(frozen=True)
class Shown:
    """O resultado de uma consulta, para a tela. Não é guardado: os registros continuam no Bling.

    Só sai junto com o fim da resposta a que pertence, e se ela for aceita.
    """

    data: dict[str, Any]


class Doing(Enum):
    """O que está sendo feito, para quem espera. A página tem a frase de cada um."""

    SEARCHING = "pesquisando"


Written = Piece | Doing | Shown | Whole  # o último é sempre `Whole`


class Writer(Protocol):
    """Quem escreve a resposta. Uma tentativa por chamada; fechar o iterador desiste do que estiver em andamento."""

    def __call__(self) -> AsyncIterator[Written]: ...


class Place(Protocol):
    """Onde a resposta vive enquanto é escrita: no banco, com a conversa, ou de passagem, em uma temporária."""

    async def state(self) -> State | None: ...

    async def finish(self, whole: Whole) -> Answer | None: ...

    async def close(self, state: State, failure: str | None = None) -> bool: ...


@dataclass(frozen=True)
class Kept:
    database: Database
    who: Identity
    begun: Begun

    async def state(self) -> State | None:
        return await conversations.still_running(self.database, self.who, self.begun.answer.id)

    async def finish(self, whole: Whole) -> Answer | None:
        try:
            return await conversations.finish(self.database, self.who, self.begun.answer.id, whole)
        except conversations.SourceGone:
            raise AnswerFailed(Failure.SOURCE) from None

    async def close(self, state: State, failure: str | None = None) -> bool:
        return await conversations.close(self.database, self.who.settling(), self.begun.answer.id, state, failure)


class _Over(Exception):
    def __init__(self, state: State) -> None:
        self.state = state
        super().__init__(state)


@dataclass(frozen=True)
class Event:
    kind: str
    data: dict[str, Any]

    def encode(self) -> bytes:
        # Uma linha só: o JSON não tem quebras, então um texto do modelo não consegue forjar outro evento.
        body = json.dumps(self.data, ensure_ascii=False, separators=(",", ":"), default=str)
        body = body.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
        return f"event: {self.kind}\ndata: {body}\n\n".encode()


BEAT = b": espera\n\n"  # um comentário: só mostra que a conexão está viva

_closing: set[asyncio.Task[None]] = set()


async def _abandon(
    step: asyncio.Task[Written] | None,
    source: AsyncIterator[Written],
    place: Place | None,
) -> None:
    """Cancela o que o modelo ainda faria e diz que a resposta não terminou. Nada parcial é guardado.

    Se o acesso já acabou, a linha fica como está: ninguém a lê, e o prazo dela a encerra.
    """
    if step is not None:
        step.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await step
    with suppress(Exception):
        await source.aclose()  # type: ignore[attr-defined]
    if place is not None:
        with suppress(AccessDenied, DatabaseError):
            await place.close(State.INTERRUPTED)


async def answer_events(
    place: Place,
    begun: Begun,
    write: Writer,
    allowed: Callable[[], Awaitable[object]],
    view: Callable[[Answer], dict[str, Any]],
) -> AsyncIterator[bytes]:
    """`allowed` levanta uma exceção se a sessão ou o perfil não permitirem mais."""
    ids = {"conversa": begun.conversation, "pergunta": begun.question, "resposta": begun.answer.id}
    if not begun.mine:  # o mesmo pedido outra vez: conta como está, sem gerar de novo
        yield Event("fim", {**ids, "situacao": view(begun.answer), "mensagem": None}).encode()
        return
    yield Event("inicio", {**ids, "tentativa": begun.answer.attempt}).encode()

    async def check() -> None:
        try:
            await allowed()
            state = await place.state()
        except DatabaseError:
            raise
        except Exception:  # sessão encerrada, empresa trocada, vínculo ou perfil retirado
            raise _Over(State.INTERRUPTED) from None
        if state is not State.RUNNING:
            raise _Over(state or State.INTERRUPTED)

    source = write()
    ends = time.monotonic() + max(0.0, (begun.deadline - datetime.now(UTC)).total_seconds())
    checked = time.monotonic()
    step: asyncio.Task[Written] | None = None
    length, settled, shown = 0, False, b""
    ended: dict[str, Any]
    try:
        try:
            while True:
                step = step or asyncio.ensure_future(anext(source))
                left = ends - time.monotonic()
                if left <= 0:
                    raise AnswerFailed(Failure.TIMEOUT)
                await asyncio.wait({step}, timeout=min(TICK_SECONDS, left))
                if time.monotonic() - checked >= TICK_SECONDS:
                    await check()
                    checked = time.monotonic()
                    if not step.done():
                        yield BEAT
                if not step.done():
                    continue
                found = step.result()
                step = None
                if isinstance(found, Whole):
                    await check()
                    kept = await place.finish(found)
                    if kept is None:
                        raise _Over(await place.state() or State.INTERRUPTED)
                    settled = True
                    # Um envio só, logo depois da transação que conferiu tudo. O que já saiu não volta.
                    yield shown + Event("fim", {**ids, "situacao": view(kept), "mensagem": None}).encode()
                    return
                if isinstance(found, Piece):
                    length += len(found.text)
                    if length > MAX_TEXT:
                        raise AnswerFailed(Failure.TOO_LONG)
                    yield Event("texto", {"texto": found.text}).encode()
                elif isinstance(found, Doing):
                    yield Event("andamento", {"etapa": found.value}).encode()
                else:
                    # A sessão valer não basta: quem sabe do que estes dados dependem é a resposta que vem depois.
                    shown += Event("dados", found.data).encode()
        except _Over as over:
            settled = over.state is not State.INTERRUPTED and over.state is not State.RUNNING
            state = State.INTERRUPTED if over.state is State.RUNNING else over.state
            ended = {"situacao": view(Answer(begun.answer.id, begun.answer.attempt, state)), "mensagem": _ENDED[state]}
        except AccessDenied:
            state = State.INTERRUPTED
            ended = {"situacao": view(Answer(begun.answer.id, begun.answer.attempt, state)), "mensagem": _ENDED[state]}
        except Exception as exc:
            failed = exc if isinstance(exc, AnswerFailed) else AnswerFailed(Failure.INTERNAL)
            if failed is not exc:  # só o tipo: o texto de uma exceção pode trazer a pergunta
                logger.error("Assistente: falha inesperada ao responder (%s).", type(exc).__name__)
            with suppress(AccessDenied, DatabaseError):
                settled = await place.close(State.FAILED, failed.failure)
            failure = Answer(begun.answer.id, begun.answer.attempt, State.FAILED, failure=failed.failure)
            ended = {"situacao": view(failure), "mensagem": failed.shown}
        yield Event("fim", {**ids, **ended}).encode()
    finally:
        # Também quando a página fechou. À parte: esta tarefa pode estar sendo cancelada, e cada espera dela também.
        task = asyncio.get_running_loop().create_task(_abandon(step, source, None if settled else place))
        _closing.add(task)
        task.add_done_callback(_closing.discard)


async def settled() -> None:
    """Espera as respostas interrompidas serem gravadas: antes de fechar o banco, e nos testes."""
    while _closing:
        done, _ = await asyncio.wait(_closing)
        # Aqui, e não só no aviso da tarefa: ele ainda não rodou, e a volta seguinte não esperaria nada.
        _closing.difference_update(done)


class EventStream(StreamingResponse):
    media_type = "text/event-stream"

    def __init__(self, content: AsyncIterator[bytes], status_code: int = 200) -> None:
        self._source = content
        super().__init__(content, status_code, headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    async def stream_response(self, send: Send) -> None:
        async def bounded(message: Message) -> None:
            async with asyncio.timeout(SEND_SECONDS):
                await send(message)

        try:
            await super().stream_response(bounded)
        except TimeoutError:
            logger.warning("Assistente: a página parou de ler uma resposta, e ela foi encerrada.")
        finally:
            await self._source.aclose()  # type: ignore[attr-defined]
