"""A memória da própria pessoa e a conversa que não é guardada. Regras em docs/ASSISTANT.md."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.assistant import memory, temporary
from app.assistant.conversations import Answer, Kind, State, Turn
from app.assistant.memory import Item, Origin
from app.assistant.streaming import EventStream
from app.routers.conversations import KINDS, ModelChoice, answer_stream, answer_view, conversation_refusals, ready
from app.routers.guard import AccessRefused, Reason, database_of
from app.routers.team import Done, identity_of

router = APIRouter(tags=["memória"])

ORIGINS = {Origin.SETTINGS: "configuracoes", Origin.CONVERSATION: "conversa"}
MAX_BEFORE = 6
_KINDS = {name: kind for kind, name in KINDS.items()}


class ItemView(BaseModel):
    id: UUID
    texto: str
    origem: Literal["configuracoes", "conversa"]
    conversa: UUID | None = Field(description="De onde veio, enquanto a conversa existir.")
    criada_em: datetime
    alterada_em: datetime | None


class MemoryView(BaseModel):
    ativa: bool
    itens: list[ItemView]
    maximo: int = memory.MAX_ITEMS


class Switch(BaseModel):
    ativa: bool


# O tamanho certo é conferido em memory.checked, com uma frase para a pessoa.
Remembered = Annotated[str, StringConstraints(max_length=1000)]


class NewItem(BaseModel):
    texto: Remembered
    conversa: UUID | None = None


class ItemChange(BaseModel):
    texto: Remembered


@contextmanager
def _refusals() -> Iterator[None]:
    with conversation_refusals():
        try:
            yield
        except memory.Refused as exc:
            raise AccessRefused(422, Reason.REJECTED, str(exc)) from None


def _view(item: Item) -> ItemView:
    return ItemView(
        id=item.id,
        texto=item.text,
        origem=ORIGINS[item.origin],
        conversa=item.conversation,
        criada_em=item.created_at,
        alterada_em=item.changed_at,
    )


@router.get("/memoria")
async def show_memory(request: Request) -> MemoryView:
    """O que a pessoa mandou lembrar nesta empresa. Ninguém mais lê."""
    found = await memory.read(database_of(request), identity_of(request))
    return MemoryView(ativa=found.enabled, itens=[_view(item) for item in found.items])


@router.post("/memoria/situacao")
async def switch_memory(wanted: Switch, request: Request) -> Done:
    """Liga ou desliga. Desligada, nada é usado nem guardado, e o que já existia continua até ser apagado."""
    await memory.switch(database_of(request), identity_of(request), wanted.ativa)
    return Done()


@router.post("/memoria/itens", status_code=201)
async def remember(new: NewItem, request: Request) -> ItemView:
    with _refusals():
        return _view(await memory.add(database_of(request), identity_of(request), new.texto, new.conversa))


@router.post("/memoria/itens/{id_item}")
async def change_item(id_item: UUID, change: ItemChange, request: Request) -> ItemView:
    with _refusals():
        return _view(await memory.edit(database_of(request), identity_of(request), id_item, change.texto))


@router.post("/memoria/itens/{id_item}/exclusao")
async def forget_item(id_item: UUID, request: Request) -> Done:
    await memory.forget(database_of(request), identity_of(request), id_item)
    return Done()


@router.post("/memoria/exclusao")
async def forget_everything(request: Request) -> Done:
    await memory.forget(database_of(request), identity_of(request))
    return Done()


# --- conversa temporária ----------------------------------------------------------------------


class Exchange(BaseModel):
    """Uma troca que só a página tem. Vale como o que a pessoa disse, e nunca como uma autorização."""

    model_config = ConfigDict(extra="forbid")

    pergunta: Annotated[str, StringConstraints(min_length=1, max_length=1000)]
    tipo: Literal["geral", "esclarecimento", "consulta", "recusa"]
    resposta: Annotated[str, StringConstraints(max_length=4000)] = Field(description="Vazia, se foi uma consulta.")
    consulta: dict[str, Any] | None = Field(None, description="Os critérios recebidos no `fim` daquela resposta.")


class PassingQuestion(BaseModel):
    mensagem: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    anteriores: list[Exchange] = Field([], max_length=MAX_BEFORE)
    modelo: ModelChoice = None
    chave: UUID | None = Field(None, description="A mesma ao tentar de novo: as tentativas somam em um limite só.")


def _turn(number: int, one: Exchange) -> Turn:
    kind = _KINDS[one.tipo]
    body = "" if kind is Kind.LOOKUP else one.resposta  # o que o Bling trouxe não volta para o modelo
    answer = Answer(uuid4(), 1, State.DONE, kind, body, {"consulta": one.consulta} if one.consulta else None)
    return Turn(answer.id, number, one.pergunta, datetime.now(UTC), answer)


def _passing_view(answer: Answer) -> dict[str, Any]:
    """Com os critérios da consulta: sem o banco, é a página que os devolve na pergunta seguinte."""
    return {**answer_view(answer).model_dump(mode="json"), "consulta": (answer.detail or {}).get("consulta")}


@router.post("/conversa-temporaria", response_class=EventStream)
async def ask_in_passing(asked: PassingQuestion, request: Request) -> EventStream:
    """Responde sem guardar a pergunta nem a resposta. Os eventos são os de uma conversa comum."""
    assistant = await ready(request, asked.modelo)
    database, who = database_of(request), identity_of(request)
    before = [_turn(number, one) for number, one in enumerate(asked.anteriores, 1)]
    with conversation_refusals():
        begun = await temporary.begin(database, who, asked.mensagem, before)
    begun = replace(begun, choice=asked.modelo, key=asked.chave)
    return answer_stream(request, assistant, begun, temporary.Passing(database, who, begun), _passing_view)


@router.post("/conversa-temporaria/{id_resposta}/parada")
async def stop_in_passing(id_resposta: UUID, request: Request) -> Done:
    await temporary.stop(database_of(request), identity_of(request), id_resposta)
    return Done()
