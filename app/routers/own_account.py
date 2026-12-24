"""As sessões abertas, o e-mail, o nome e as preferências da própria pessoa."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from app.access.own_account import (
    NameChangedElsewhere,
    NameRefused,
    cancel_change,
    change_name,
    confirm_change,
    end_session,
    label_session,
    list_sessions,
    pending_change,
    save_preferences,
)
from app.access.own_account import request_change as ask
from app.http_security import SESSION_COOKIE
from app.routers.guard import database_of
from app.routers.sessions import EmailCode, Entered, PreferencesView, Theme, enter, explained

router = APIRouter(prefix="/sessao", tags=["própria conta"])


class OpenSession(BaseModel):
    """Sem aparelho nem endereço: a aplicação não os guarda. O apelido é o que a própria pessoa escreveu."""

    id: UUID
    esta: bool = Field(description="É a deste navegador.")
    completa: bool = Field(description="Falso para uma entrada que parou no meio, sem acesso a nenhuma empresa.")
    empresa: str | None
    aberta_em: datetime
    usada_em: datetime
    apelido: str | None


class SessionEnded(BaseModel):
    encerrada: bool = Field(description="Falso se ela já tinha terminado.")


class NewEmail(BaseModel):
    email: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=254)]


class EmailRequested(BaseModel):
    """A mesma resposta, exista ou não outra conta com o endereço."""

    resultado: Literal["pedido"] = "pedido"


class PendingEmail(BaseModel):
    email: str | None = None
    valido_ate: datetime | None = None


class OwnName(BaseModel):
    nome: Annotated[str, StringConstraints(max_length=200)]
    nome_atual: Annotated[str, StringConstraints(max_length=200)] = Field(description="O que a tela mostrava.")


class NameSaved(BaseModel):
    nome: str


class PreferencesChange(BaseModel):
    """Só o que for enviado muda."""

    tema: Theme | None = None
    enter_envia: bool | None = None


class SessionLabel(BaseModel):
    apelido: Annotated[str, StringConstraints(max_length=200)] = Field(description="Vazio retira o apelido.")


class LabelSaved(BaseModel):
    apelido: str | None


class ChangeCancelled(BaseModel):
    resultado: Literal["cancelado", "nada_a_cancelar"]


def _token(request: Request) -> str:
    return request.cookies.get(SESSION_COOKIE, "")


@router.get("/abertas")
async def open_sessions(request: Request) -> list[OpenSession]:
    with explained(refused_status=403):
        rows = await list_sessions(database_of(request), request.app.state.access, _token(request))
    return [
        OpenSession(
            id=row.session_id,
            esta=row.this_one,
            completa=row.step == "ready",
            empresa=row.company,
            aberta_em=row.created_at,
            usada_em=row.last_activity_at,
            apelido=row.label,
        )
        for row in rows
    ]


@router.post("/abertas/{id_sessao}/encerramento")
async def end_one(id_sessao: UUID, request: Request) -> SessionEnded:
    """Outra sessão da própria pessoa. A deste navegador termina em /sessao/saida, que também apaga o cookie."""
    with explained(refused_status=403):
        ended = await end_session(database_of(request), request.app.state.access, _token(request), id_sessao)
    return SessionEnded(encerrada=ended)


@router.get("/novo-email")
async def pending(request: Request) -> PendingEmail:
    found = await pending_change(database_of(request), request.state.session.user_id)
    return PendingEmail(email=found[0], valido_ate=found[1]) if found else PendingEmail()


@router.post("/novo-email", status_code=202)
async def request_change(answer: NewEmail, request: Request) -> EmailRequested:
    """O endereço atual continua valendo até a pessoa confirmar o novo."""
    with explained(refused_status=403):
        await ask(database_of(request), request.app.state.access, _token(request), answer.email)
    return EmailRequested()


@router.post("/novo-email/confirmacao")
async def confirm(answer: EmailCode, request: Request, response: Response) -> Entered:
    with explained(refused_status=403):
        opened = await confirm_change(
            database_of(request), request.app.state.access, _token(request), answer.codigo.get_secret_value()
        )
    return enter(response, opened)


@router.post("/novo-email/cancelamento")
async def cancel(request: Request) -> ChangeCancelled:
    with explained(refused_status=403):
        done = await cancel_change(database_of(request), request.app.state.access, _token(request))
    return ChangeCancelled(resultado="cancelado" if done else "nada_a_cancelar")


@router.post("/nome")
async def rename(answer: OwnName, request: Request) -> NameSaved:
    """O próprio nome. A pessoa vem da sessão: nenhum identificador é aceito."""
    try:
        with explained(refused_status=403):
            name = await change_name(
                database_of(request), request.app.state.access, _token(request), answer.nome, answer.nome_atual
            )
    except NameRefused as exc:
        raise HTTPException(422, str(exc)) from None
    except NameChangedElsewhere as exc:
        raise HTTPException(409, str(exc)) from None
    return NameSaved(nome=name)


@router.post("/preferencias")
async def prefer(answer: PreferencesChange, request: Request) -> PreferencesView:
    with explained(refused_status=403):
        saved = await save_preferences(
            database_of(request), request.app.state.access, _token(request), answer.tema, answer.enter_envia
        )
    return PreferencesView(tema=saved.theme, enter_envia=saved.enter_sends)


@router.post("/apelido")
async def label(answer: SessionLabel, request: Request) -> LabelSaved:
    """Como a pessoa chama o acesso que está usando. Vale até ele terminar."""
    try:
        with explained(refused_status=403):
            saved = await label_session(database_of(request), request.app.state.access, _token(request), answer.apelido)
    except NameRefused as exc:
        raise HTTPException(422, str(exc)) from None
    return LabelSaved(apelido=saved)
