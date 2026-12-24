"""Recuperar a senha sem ter entrado. O código do link vem no corpo, nunca no endereço."""

import asyncio
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, SecretStr, StringConstraints

from app.access.accounts import normalize_email
from app.access.origins import watched
from app.access.recovery import request_reset, reset_password, view_reset
from app.routers.guard import database_of
from app.routers.sessions import explained

router = APIRouter(prefix="/senha", tags=["senha"])

# Pedir para uma conta que existe grava uma mensagem; para outra, não. Esperar até aqui esconde a diferença.
_SAME_TIME_SECONDS = 0.4


class ResetRequest(BaseModel):
    email: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=254)]


class ResetRequested(BaseModel):
    """A mesma resposta para qualquer endereço, com ou sem conta."""

    resultado: Literal["pedido"] = "pedido"


class ResetLink(BaseModel):
    codigo: Annotated[SecretStr, Field(max_length=200)]


class ResetPreview(BaseModel):
    email: str
    segundo_fator: bool = Field(description="Se também será preciso um código.")


class NewPassword(ResetLink):
    nova_senha: Annotated[SecretStr, Field(min_length=1, max_length=1000)]
    codigo_autenticador: Annotated[
        SecretStr, Field(SecretStr(""), max_length=60, description="Do aplicativo ou de emergência, de quem os usa.")
    ]


class PasswordReset(BaseModel):
    resultado: Literal["trocada"] = "trocada"


@router.post("/recuperacao", status_code=202)
async def request_link(answer: ResetRequest, request: Request) -> ResetRequested:
    finish = time.monotonic() + _SAME_TIME_SECONDS
    database, settings = database_of(request), request.app.state.access
    with explained(refused_status=403):
        subject = f"email:{normalize_email(answer.email)}"
        async with watched(database, settings, request, subject, always=True):
            await request_reset(database, answer.email)
    await asyncio.sleep(max(0.0, finish - time.monotonic()))
    return ResetRequested()


@router.post("/consulta")
async def view(link: ResetLink, request: Request) -> ResetPreview:
    """Diz de quem é o link, sem gastá-lo."""
    with explained(refused_status=403):
        found = await view_reset(database_of(request), link.codigo.get_secret_value())
    return ResetPreview(email=found.email, segundo_fator=found.has_factor)


@router.post("/redefinicao")
async def reset(answer: NewPassword, request: Request) -> PasswordReset:
    """Troca a senha e encerra todas as sessões da pessoa. Não entra: ela usa a senha nova em seguida."""
    settings = request.app.state.access
    code = answer.codigo.get_secret_value()
    with explained(refused_status=403):
        async with watched(database_of(request), settings, request, f"link:{code}"):
            await reset_password(
                database_of(request),
                settings,
                code,
                answer.nova_senha.get_secret_value(),
                answer.codigo_autenticador.get_secret_value().strip(),
            )
    return PasswordReset()
