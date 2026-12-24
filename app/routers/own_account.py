"""As sessões abertas e o e-mail da própria pessoa."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from app.access.own_account import cancel_change, confirm_change, end_session, list_sessions, pending_change
from app.access.own_account import request_change as ask
from app.http_security import SESSION_COOKIE
from app.routers.guard import database_of
from app.routers.sessions import EmailCode, Entered, enter, explained

router = APIRouter(prefix="/sessao", tags=["própria conta"])


class OpenSession(BaseModel):
    """Sem aparelho nem endereço: a aplicação não os guarda."""

    id: UUID
    esta: bool = Field(description="É a deste navegador.")
    completa: bool = Field(description="Falso para uma entrada que parou no meio, sem acesso a nenhuma empresa.")
    empresa: str | None
    aberta_em: datetime
    usada_em: datetime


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
