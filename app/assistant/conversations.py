"""As conversas de uma pessoa: guardar, listar, procurar e apagar. Quem decide de quem elas são é o banco.

Reler também é um acesso. Uma resposta que trouxe dados da loja guarda a permissão e as unidades que exigiu, e só
aparece para quem ainda as tem.
"""

import base64
import binascii
import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import Row, delete, exists, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.capabilities import refusal
from app.access.context import Identity, Operation, company_transaction
from app.access.permissions import Access, Permission, Reach
from app.assistant import settings
from app.assistant.proof import Needs, Proof, holds, written
from app.assistant.settings import Grant
from app.database.engine import Database
from app.database.models import Attachment, ChatAnswer, ChatQuestion, ChatTemporaryRun, Conversation

PAGE = 30
MESSAGES = 30
MAX_PINNED = 20
MAX_CONVERSATIONS = 1000
MAX_QUESTIONS = 300
MAX_VERSIONS = 10  # respostas prontas de uma pergunta. O custo tem o limite dele, somado em todas
MAX_RUNNING = 2  # respostas de uma pessoa ao mesmo tempo, em conversas diferentes
TITLE = 60
ANSWER_SECONDS = 60


class State(StrEnum):
    RUNNING = "running"
    DONE = "done"
    STOPPED = "stopped"  # a pessoa pediu para parar
    FAILED = "failed"
    INTERRUPTED = "interrupted"  # a página fechou, o acesso mudou ou o processo caiu


class Kind(StrEnum):
    GENERAL = "general"  # conhecimento geral, sem consultar a loja
    CLARIFY = "clarify"  # falta algo para responder
    LOOKUP = "lookup"  # uma consulta feita pela aplicação
    REFUSED = "refused"  # a aplicação não pode ou não sabe fazer


class NotFound(Exception):
    """Não existe, foi apagada ou é de outra pessoa. A resposta é a mesma."""

    def __init__(self) -> None:
        super().__init__("Conversa não encontrada.")


class Conflict(Exception):
    """O pedido não se aplica à conversa como ela está agora. A frase pode ser mostrada."""


class BadCursor(ValueError):
    pass


@dataclass(frozen=True)
class Summary:
    id: uuid.UUID
    title: str | None
    last_at: datetime
    pinned: bool
    archived: bool


@dataclass(frozen=True)
class Listing:
    pinned: tuple[Summary, ...]  # só na primeira página
    recent: tuple[Summary, ...]
    cursor: str | None


@dataclass(frozen=True)
class Answer:
    id: uuid.UUID
    attempt: int
    state: State
    kind: Kind | None = None
    body: str | None = None
    detail: dict[str, Any] | None = None
    withheld: bool = False  # terminou, e a pessoa já não pode ver o que ela traz
    failure: str | None = None
    rating: int | None = None
    ended_at: datetime | None = None


@dataclass(frozen=True)
class Turn:
    id: uuid.UUID
    number: int
    question: str
    asked_at: datetime
    answer: Answer | None  # a que vale: a escolhida, a última que terminou ou, sem nenhuma, a última tentativa
    versions: tuple[int, ...] = ()  # as tentativas que terminaram
    pending: Answer | None = None  # uma tentativa mais nova que a última versão, em andamento ou sem terminar


@dataclass(frozen=True)
class Opened:
    summary: Summary
    turns: tuple[Turn, ...]  # das mais antigas para as mais novas
    before: int | None  # para pedir as anteriores


@dataclass(frozen=True)
class Whole:
    """Uma resposta inteira, com o que ler de novo vai exigir e, se ela tem dados da loja, a prova do que foi lido."""

    kind: Kind
    body: str
    detail: dict[str, Any] | None = None
    needs: Needs | None = None
    units: frozenset[uuid.UUID] | None = None
    uses: frozenset[uuid.UUID] = frozenset()  # os arquivos que entraram na resposta
    proof: Proof | None = None
    approval: tuple[Grant, str] | None = None  # a do começo da pergunta, e o modelo que respondeu

    def __post_init__(self) -> None:
        if self.kind is Kind.LOOKUP and self.needs is None:
            raise ValueError("Uma resposta com dados da loja precisa dizer que permissão ela exige.")


class SourceGone(Exception):
    """Um arquivo usado na resposta foi apagado enquanto ela era escrita."""


def title_of(question: str) -> str:
    """O começo da primeira pergunta. Feito aqui: resumir com um modelo custaria uma chamada por conversa."""
    text = " ".join(question.split())
    if len(text) <= TITLE:
        return text
    cut = text[: TITLE - 1]
    return f"{cut.rsplit(' ', 1)[0] if ' ' in cut[20:] else cut}…"


async def deliverable(operation: Operation, whole: Whole) -> bool:
    """Se a resposta pode sair e ser guardada agora. A entrega vale pelo que o banco diz nesta transação."""
    units = sorted(whole.units) if whole.units is not None else None
    if not still_sees(operation.access, written(whole.needs), units):
        return False
    if whole.approval is not None:
        grant, model = whole.approval
        who = Identity(operation.access.user_id, operation.access.company_id)
        if not (await settings.read_in(operation.session, who)).honours(grant, model):
            return False
    return whole.proof is None or await holds(operation, whole.proof)


def still_sees(access: Access, needs: str | None, units: Sequence[uuid.UUID] | None) -> bool:
    """Se quem lê agora poderia fazer a mesma consulta. Uma permissão que não existe mais é um não."""
    if needs is None:
        return True
    try:
        permissions = [Permission(one) for one in needs.split("+")]
    except ValueError:
        return False
    if units is not None and not access.reaches(units):  # também o que todos podem perguntar, se veio de uma unidade
        return False
    return all(
        refusal(access, one) is None and (units is not None or access.reach(one) is Reach.COMPANY)
        for one in permissions
    )


def _cursor(last: Row) -> str:
    return base64.urlsafe_b64encode(f"{last.last_at.isoformat()}|{last.id}".encode()).decode().rstrip("=")


def _position(cursor: str) -> tuple[datetime, uuid.UUID]:
    """Só uma posição na lista da própria pessoa: não dá acesso a nada, então não precisa ser assinado."""
    try:
        text = base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True).decode()
        moment, _, item = text.partition("|")
        found = datetime.fromisoformat(moment), uuid.UUID(item)
    except (ValueError, binascii.Error):
        raise BadCursor from None
    if found[0].tzinfo is None:
        raise BadCursor
    return found


def _summary(row: Any) -> Summary:
    return Summary(row.id, row.title, row.last_at, row.pinned_at is not None, row.archived_at is not None)


async def _hold_the_list(session: AsyncSession, who: Identity) -> None:
    """A lista de uma pessoa em uma empresa, uma mudança por vez, até o fim desta transação.

    Contar e depois gravar não basta: duas abas contariam o mesmo número e passariam juntas do limite. Vem sempre antes
    de travar uma conversa. Perguntar trava a conversa e nunca pede esta, então ninguém espera em círculo.
    """
    key = f"conversations:{who.company_id}:{who.user_id}"
    await session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))


async def create(database: Database, who: Identity, key: uuid.UUID) -> uuid.UUID:
    """`key` vem da página: repetir o pedido devolve a mesma conversa."""
    async with company_transaction(database, who) as operation:
        session = operation.session
        known = select(Conversation.id).where(Conversation.request_key == key)
        await _hold_the_list(session, who)  # antes de procurar: o mesmo pedido pode estar sendo gravado em outra aba
        if (found := await session.scalar(known)) is not None:
            return found
        if await session.scalar(select(func.count()).select_from(Conversation)) >= MAX_CONVERSATIONS:
            raise Conflict("Você chegou ao limite de conversas guardadas. Apague as que não usa mais.")
        created = insert(Conversation).values(company_id=who.company_id, user_id=who.user_id, request_key=key)
        await session.execute(created.on_conflict_do_nothing(constraint="uq_conversations_request"))
        return (await session.scalars(known)).one()


async def listing(
    database: Database, who: Identity, *, search: str = "", archived: bool = False, cursor: str | None = None
) -> Listing:
    """As conversas com ao menos uma pergunta. A busca olha o título e as perguntas, e nunca as respostas:
    elas podem trazer algo que a pessoa já não pode ver, e achar a conversa já contaria."""
    after = _position(cursor) if cursor else None
    asked = exists().where(ChatQuestion.conversation_id == Conversation.id)
    wanted = [asked, Conversation.archived_at.is_not(None) if archived else Conversation.archived_at.is_(None)]
    if term := " ".join(search.split()):
        folded = func.chat_fold(term)
        wanted.append(
            or_(
                func.strpos(func.chat_fold(Conversation.title), folded) > 0,
                asked.where(func.strpos(func.chat_fold(ChatQuestion.body), folded) > 0),
            )
        )
    recent = [*wanted, Conversation.pinned_at.is_(None)]
    if after:
        recent.append(tuple_(Conversation.last_at, Conversation.id) < after)
    async with company_transaction(database, who) as operation:
        session = operation.session
        pinned: Sequence[Conversation] = ()
        if not after and not archived:
            pinned = (
                await session.scalars(
                    select(Conversation)
                    .where(*wanted, Conversation.pinned_at.is_not(None))
                    .order_by(Conversation.pinned_at.desc(), Conversation.id)
                )
            ).all()
        rows = (
            await session.scalars(
                select(Conversation)
                .where(*recent)
                .order_by(Conversation.last_at.desc(), Conversation.id.desc())
                .limit(PAGE + 1)
            )
        ).all()
    page = rows[:PAGE]
    return Listing(
        tuple(map(_summary, pinned)), tuple(map(_summary, page)), _cursor(page[-1]) if len(rows) > PAGE else None
    )


def _answer(row: ChatAnswer, access: Access, now: datetime) -> Answer:
    state = State(row.state)
    if state is State.RUNNING and row.deadline_at <= now:
        state = State.INTERRUPTED  # quem a gerava caiu; a próxima pergunta grava isto
    sees = still_sees(access, row.needs, row.units)
    return Answer(
        id=row.id,
        attempt=row.attempt,
        state=state,
        kind=Kind(row.kind) if row.kind else None,
        body=row.body if sees else None,
        detail=row.detail if sees else None,
        withheld=not sees,
        failure=row.failure,
        rating=row.rating,
        ended_at=row.ended_at,
    )


async def _found(session: AsyncSession, conversation: uuid.UUID, *, lock: bool = False) -> Conversation:
    query = select(Conversation).where(Conversation.id == conversation)
    found = await session.scalar(query.with_for_update() if lock else query)
    if found is None:
        raise NotFound
    return found


async def opened(database: Database, who: Identity, conversation: uuid.UUID, before: int | None = None) -> Opened:
    async with company_transaction(database, who) as operation:
        session = operation.session
        found = await _found(session, conversation)
        earlier = [ChatQuestion.number < before] if before else []
        questions = (
            await session.scalars(
                select(ChatQuestion)
                .where(ChatQuestion.conversation_id == conversation, *earlier)
                .order_by(ChatQuestion.number.desc())
                .limit(MESSAGES + 1)
            )
        ).all()
        page = questions[:MESSAGES]
        turns = await _turns(session, page[::-1], operation.access)
    return Opened(_summary(found), turns, page[-1].number if len(questions) > MESSAGES else None)


async def _turns(session: AsyncSession, questions: Sequence[ChatQuestion], access: Access) -> tuple[Turn, ...]:
    """Cada pergunta com a versão que vale. Das outras, só o número: o texto delas é lido quando a pessoa as escolhe."""
    tried: dict[uuid.UUID, list[Any]] = {}
    for row in await session.execute(
        select(ChatAnswer.id, ChatAnswer.question_id, ChatAnswer.attempt, ChatAnswer.state)
        .where(ChatAnswer.question_id.in_([question.id for question in questions]))
        .order_by(ChatAnswer.question_id, ChatAnswer.attempt)
    ):
        tried.setdefault(row.question_id, []).append(row)
    picked = {}
    for question in questions:
        rows = tried.get(question.id, [])
        done = [row for row in rows if row.state == State.DONE]
        chosen = [row for row in done if row.attempt == question.shown_attempt]
        shown = (chosen or done or rows)[-1:]
        newer = [rows[-1]] if done and rows[-1].state != State.DONE else []
        picked[question.id] = shown, tuple(row.attempt for row in done), newer
    wanted = [row.id for shown, _, newer in picked.values() for row in (*shown, *newer)]
    now = await session.scalar(select(func.clock_timestamp()))
    full = {
        row.id: _answer(row, access, now)
        for row in await session.scalars(select(ChatAnswer).where(ChatAnswer.id.in_(wanted)))
    }
    return tuple(
        Turn(
            question.id,
            question.number,
            question.body,
            question.asked_at,
            next((full[row.id] for row in picked[question.id][0]), None),
            picked[question.id][1],
            next((full[row.id] for row in picked[question.id][2]), None),
        )
        for question in questions
    )


async def show_version(
    database: Database, who: Identity, conversation: uuid.UUID, question: uuid.UUID, attempt: int
) -> Turn:
    """A versão que passa a valer, também para o que a próxima pergunta aproveita. Nenhuma é apagada nem mudada."""
    async with company_transaction(database, who) as operation:
        session = operation.session
        await _found(session, conversation, lock=True)
        done = exists().where(
            ChatAnswer.question_id == question, ChatAnswer.attempt == attempt, ChatAnswer.state == State.DONE
        )
        changed = await session.scalar(
            update(ChatQuestion)
            .where(ChatQuestion.id == question, ChatQuestion.conversation_id == conversation, done)
            .values(shown_attempt=attempt)
            .returning(ChatQuestion)
        )
        if changed is None:
            raise NotFound
        return (await _turns(session, [changed], operation.access))[0]


async def change(
    database: Database,
    who: Identity,
    conversation: uuid.UUID,
    *,
    title: str | None = None,
    pinned: bool | None = None,
    archived: bool | None = None,
) -> Summary:
    """Fixar tira do arquivo, e arquivar desafixa: uma conversa não fica nos dois lugares."""
    async with company_transaction(database, who) as operation:
        session = operation.session
        if pinned:
            await _hold_the_list(session, who)
        found = await _found(session, conversation, lock=True)
        now = datetime.now(UTC)
        values: dict[str, Any] = {}
        if title is not None:
            values["title"] = title
        if pinned is not None:
            values["pinned_at"] = (found.pinned_at or now) if pinned else None
        if archived is not None:
            values["archived_at"] = (found.archived_at or now) if archived else None
        if archived:
            values["pinned_at"] = None
        elif pinned:
            values["archived_at"] = None
            others = await session.scalar(
                select(func.count())
                .select_from(Conversation)
                .where(Conversation.pinned_at.is_not(None), Conversation.id != conversation)
            )
            if others >= MAX_PINNED:
                raise Conflict(f"Você já fixou {MAX_PINNED} conversas. Solte uma delas antes.")
        if values:
            await session.execute(update(Conversation).where(Conversation.id == conversation).values(**values))
            await session.refresh(found)
        return _summary(found)


async def erase(database: Database, who: Identity, conversation: uuid.UUID) -> None:
    """Apaga a conversa, as perguntas e as respostas, inclusive a que estiver sendo gerada. Repetir não é erro."""
    async with company_transaction(database, who) as operation:
        await operation.session.execute(delete(Conversation).where(Conversation.id == conversation))


# --- a geração de uma resposta ----------------------------------------------------------------


@dataclass(frozen=True)
class Begun:
    """A resposta que esta requisição deve gerar, ou a que já existia para o mesmo pedido."""

    conversation: uuid.UUID
    question: uuid.UUID
    text: str
    answer: Answer
    mine: bool  # False: outra requisição já a gerou ou está gerando
    deadline: datetime
    choice: str | None = None  # o modelo que a pessoa escolheu; None é o modo automático
    attachments: tuple[uuid.UUID, ...] = ()
    grant: Grant | None = None  # o que a empresa aprovava neste instante
    before: tuple[Turn, ...] | None = None  # uma conversa temporária traz as próprias trocas: não há onde lê-las
    key: uuid.UUID | None = None  # a pergunta de uma temporária, repetida pela página ao tentar de novo

    @property
    def task(self) -> uuid.UUID:
        """O que o limite por pergunta soma: a mesma em todas as tentativas e em qualquer modelo."""
        return self.key or self.question

    @property
    def temporary(self) -> bool:
        return self.before is not None


async def _settle_lost(session: AsyncSession, conversation: uuid.UUID, now: datetime) -> None:
    await session.execute(
        update(ChatAnswer)
        .where(
            ChatAnswer.conversation_id == conversation,
            ChatAnswer.state == State.RUNNING,
            ChatAnswer.deadline_at <= now,
        )
        .values(state=State.INTERRUPTED, ended_at=now)
    )


async def wait_for_a_place(session: AsyncSession, who: Identity) -> datetime:
    """Uma pessoa por vez, só nesta transação: sem isso, várias abas passariam do limite juntas.

    As temporárias contam junto. As que uma queda deixou para trás são apagadas aqui.
    """
    await session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(f"chat:{who.user_id}", 0))))
    now = await session.scalar(select(func.clock_timestamp()))
    await session.execute(delete(ChatTemporaryRun).where(ChatTemporaryRun.deadline_at <= now))
    kept = select(func.count()).where(ChatAnswer.state == State.RUNNING, ChatAnswer.deadline_at > now)
    passing = select(func.count()).select_from(ChatTemporaryRun)
    if await session.scalar(kept) + await session.scalar(passing) >= MAX_RUNNING:
        raise Conflict("Você já tem outras respostas sendo escritas. Espere ou pare uma delas.")
    return now


async def _start(
    session: AsyncSession, who: Identity, found: Conversation, question: ChatQuestion, access: Access, seconds: float
) -> Begun:
    """A próxima tentativa desta pergunta. A conversa já está travada."""
    await _settle_lost(session, found.id, await session.scalar(select(func.clock_timestamp())))
    running = await session.scalar(
        select(ChatAnswer.id).where(ChatAnswer.conversation_id == found.id, ChatAnswer.state == State.RUNNING)
    )
    if running is not None:
        raise Conflict(
            "Outra resposta desta conversa ainda está sendo escrita. Espere ou pare a que está em andamento."
        )
    now = await wait_for_a_place(session, who)
    last = await session.scalar(select(func.max(ChatAnswer.attempt)).where(ChatAnswer.question_id == question.id))
    row = ChatAnswer(
        company_id=who.company_id,
        user_id=who.user_id,
        conversation_id=found.id,
        question_id=question.id,
        attempt=(last or 0) + 1,
        state=State.RUNNING,
        started_at=now,
        deadline_at=now + timedelta(seconds=seconds),
    )
    session.add(row)
    await session.flush()
    await session.execute(
        update(Conversation)
        .where(Conversation.id == found.id)
        .values(last_at=now, archived_at=None, title=func.coalesce(Conversation.title, title_of(question.body)))
    )
    attached = await session.scalars(select(Attachment.id).where(Attachment.question_id == question.id))
    return Begun(
        found.id,
        question.id,
        question.body,
        _answer(row, access, now),
        True,
        row.deadline_at,
        attachments=tuple(attached),
        grant=(await settings.read_in(session, who)).grant,
    )


async def _known(session: AsyncSession, question: ChatQuestion, access: Access) -> Begun | None:
    row = await session.scalar(
        select(ChatAnswer).where(ChatAnswer.question_id == question.id).order_by(ChatAnswer.attempt.desc()).limit(1)
    )
    if row is None:
        return None
    now = await session.scalar(select(func.clock_timestamp()))
    return Begun(
        question.conversation_id, question.id, question.body, _answer(row, access, now), False, row.deadline_at
    )


async def ask(
    database: Database,
    who: Identity,
    conversation: uuid.UUID,
    key: uuid.UUID,
    text: str,
    seconds: float = ANSWER_SECONDS,
    attachments: Collection[uuid.UUID] = (),
) -> Begun:
    """Guarda a pergunta e reserva a resposta. O mesmo `key` nunca vira uma segunda pergunta."""
    async with company_transaction(database, who) as operation:
        session = operation.session
        found = await _found(session, conversation, lock=True)
        known = await session.scalar(
            select(ChatQuestion).where(ChatQuestion.conversation_id == conversation, ChatQuestion.request_key == key)
        )
        if known is not None:
            if known.body != text:
                raise Conflict("Este pedido já foi usado por outra pergunta. Recarregue a página.")
            return await _known(session, known, operation.access) or await _start(
                session, who, found, known, operation.access, seconds
            )
        last = await session.scalar(
            select(func.max(ChatQuestion.number)).where(ChatQuestion.conversation_id == conversation)
        )
        if (last or 0) >= MAX_QUESTIONS:
            raise Conflict("Esta conversa chegou ao limite de perguntas. Comece outra.")
        question = ChatQuestion(
            company_id=who.company_id,
            user_id=who.user_id,
            conversation_id=conversation,
            request_key=key,
            number=(last or 0) + 1,
            body=text,
        )
        session.add(question)
        await session.flush()
        if attachments:
            await _attach(session, question, attachments)
        return await _start(session, who, found, question, operation.access, seconds)


async def _attach(session: AsyncSession, question: ChatQuestion, attachments: Collection[uuid.UUID]) -> None:
    """Só arquivos desta conversa, já analisados e que ainda não foram com outra pergunta. Ou todos, ou nenhum."""
    changed = await session.execute(
        update(Attachment)
        .where(
            Attachment.id.in_(attachments),
            Attachment.conversation_id == question.conversation_id,
            Attachment.question_id.is_(None),
            Attachment.state == "ready",
        )
        .values(question_id=question.id)
    )
    if changed.rowcount != len(set(attachments)):
        raise Conflict("Um dos arquivos ainda está em análise, foi recusado ou foi apagado. Confira a lista.")


async def retry(
    database: Database,
    who: Identity,
    conversation: uuid.UUID,
    question: uuid.UUID,
    attempt: int,
    seconds: float = ANSWER_SECONDS,
    *,
    another: bool = False,
) -> Begun:
    """Outra tentativa, pedida pela pessoa. `attempt` é a mais nova que ela viu: dois cliques não geram duas.

    `another`: ela quer outra versão de uma resposta que já terminou. A anterior continua guardada, como estava.
    """
    async with company_transaction(database, who) as operation:
        session = operation.session
        found = await _found(session, conversation, lock=True)
        asked = await session.scalar(
            select(ChatQuestion).where(ChatQuestion.id == question, ChatQuestion.conversation_id == conversation)
        )
        known = await _known(session, asked, operation.access) if asked else None
        if asked is None or known is None:
            raise NotFound
        if known.answer.attempt != attempt or known.answer.state is State.RUNNING:
            return known
        if known.answer.state is State.DONE and not another:
            raise Conflict("Esta pergunta já foi respondida.")
        latest = await session.scalar(
            select(func.max(ChatQuestion.number)).where(ChatQuestion.conversation_id == conversation)
        )
        if asked.number != latest:
            raise Conflict("Só a última pergunta pode ser tentada de novo. Faça a pergunta outra vez.")
        await _another_fits(session, asked)
        return await _start(session, who, found, asked, operation.access, seconds)


async def _another_fits(session: AsyncSession, question: ChatQuestion) -> None:
    """Sem passar do limite de versões, e com os mesmos arquivos: sem um deles, seria a resposta de outra pergunta."""
    done = (
        await session.scalars(
            select(ChatAnswer.detail).where(ChatAnswer.question_id == question.id, ChatAnswer.state == State.DONE)
        )
    ).all()
    if len(done) >= MAX_VERSIONS:
        raise Conflict(f"Esta pergunta já tem {MAX_VERSIONS} versões. Faça a pergunta outra vez.")
    used = {uuid.UUID(one) for detail in done for one in (detail or {}).get("anexos", ())}
    kept = await session.scalars(select(Attachment.id).where(Attachment.question_id == question.id))
    if used - set(kept):
        raise Conflict("Um arquivo desta pergunta foi apagado. Faça a pergunta outra vez.")


async def still_running(database: Database, who: Identity, answer: uuid.UUID) -> State | None:
    """Como a resposta está agora; None se a conversa foi apagada ou deixou de ser desta pessoa."""
    async with company_transaction(database, who) as operation:
        state = await operation.session.scalar(select(ChatAnswer.state).where(ChatAnswer.id == answer))
        return State(state) if state else None


async def finish(database: Database, who: Identity, answer: uuid.UUID, whole: Whole) -> Answer | None:
    """Guarda a resposta inteira, se ela ainda for a que está sendo gerada e a pessoa ainda puder vê-la.

    None se perdeu para uma parada, uma exclusão, o prazo ou uma mudança de acesso.
    """
    units = sorted(whole.units) if whole.units is not None else None
    async with company_transaction(database, who) as operation:
        if not await deliverable(operation, whole):
            return None
        if whole.uses:
            # Travados até gravar: ou a exclusão chega antes, e não há resposta, ou depois, e ela só aponta para o nada.
            kept = await operation.session.scalars(
                select(Attachment.id).where(Attachment.id.in_(whole.uses)).with_for_update(read=True, key_share=True)
            )
            if len(kept.all()) != len(whole.uses):
                raise SourceGone
        row = await operation.session.scalar(
            update(ChatAnswer)
            .where(
                ChatAnswer.id == answer,
                ChatAnswer.state == State.RUNNING,
                ChatAnswer.deadline_at > func.clock_timestamp(),
            )
            .values(
                state=State.DONE,
                kind=whole.kind,
                body=whole.body,
                detail=whole.detail,
                needs=written(whole.needs),
                units=units,
                ended_at=func.clock_timestamp(),
            )
            .returning(ChatAnswer)
        )
        if row is None:
            return None
        # Uma versão nova passa a valer. Se ela falhar, a escolhida antes continua.
        await operation.session.execute(
            update(ChatQuestion)
            .where(ChatQuestion.id == row.question_id, ChatQuestion.shown_attempt.is_not(None))
            .values(shown_attempt=None)
        )
        return _answer(row, operation.access, row.started_at)


async def close(database: Database, who: Identity, answer: uuid.UUID, state: State, failure: str | None = None) -> bool:
    """Encerra sem texto uma resposta em andamento. False se ela já tinha terminado: vale o que chegou primeiro."""
    if state in (State.RUNNING, State.DONE):
        raise ValueError(state)
    async with company_transaction(database, who) as operation:
        changed = await operation.session.execute(
            update(ChatAnswer)
            .where(ChatAnswer.id == answer, ChatAnswer.state == State.RUNNING)
            .values(state=state, failure=failure, ended_at=func.clock_timestamp())
        )
        return changed.rowcount == 1


async def rate(database: Database, who: Identity, answer: uuid.UUID, rating: int | None) -> None:
    async with company_transaction(database, who) as operation:
        changed = await operation.session.execute(
            update(ChatAnswer).where(ChatAnswer.id == answer, ChatAnswer.state == State.DONE).values(rating=rating)
        )
        if changed.rowcount != 1:
            raise NotFound
