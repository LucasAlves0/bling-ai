"""O que a pessoa convidada faz com o link. Ainda não há sessão: aceitar não autentica ninguém.

O código do link vem no corpo, nunca no endereço, que fica em logs e no histórico.
"""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, SecretStr, StringConstraints

from app.access.accounts import TooManyAttempts
from app.access.invitations import State, accept, preview
from app.access.passwords import PasswordRejected, PasswordsBusy
from app.access.permissions import Role
from app.database.engine import Database
from app.database.errors import DatabaseUnavailable

router = APIRouter(prefix="/convites", tags=["convites"])

# A mesma resposta para senha errada, conta inexistente, conta bloqueada e "primeiro acesso" de quem já
# tem conta: quem convidou também tem o link, e não pode usá-lo para descobrir se a pessoa tem cadastro.
_NOT_IDENTIFIED = (
    "Não foi possível confirmar sua identidade. Confira a opção selecionada e os dados informados. "
    "Se o problema continuar, procure o administrador."
)
_CLOSED = {
    State.INVALID: (404, "Este link não é válido. Confira se ele foi copiado inteiro."),
    State.EXPIRED: (410, "Este convite venceu. Peça um novo ao administrador da empresa."),
    # Inclui o encerramento por cinco recusas.
    State.CANCELLED: (
        410,
        "Este convite foi cancelado, trocado por outro ou encerrado depois de várias tentativas. "
        "Se você não recebeu um link mais novo, peça um ao administrador da empresa.",
    ),
    State.USED: (
        410,
        "Este convite já foi utilizado. Se você ainda não conseguiu concluir seu cadastro, "
        "entre em contato com o administrador da empresa.",
    ),
    State.WITHDRAWN: (
        410,
        "Este convite não vale mais, porque algo mudou na empresa. Peça um novo ao administrador da empresa.",
    ),
    State.REFUSED: (403, _NOT_IDENTIFIED),
    State.CONFLICT: (409, "Outra confirmação aconteceu ao mesmo tempo. Tente de novo."),
}


class InvitationLink(BaseModel):
    codigo: Annotated[SecretStr, Field(max_length=200)]


class InvitationPreview(BaseModel):
    empresa: str
    perfil: Role
    unidades: list[str]
    email: str = Field(description="O e-mail convidado, que será o do cadastro.")
    valido_ate: datetime


class FirstAccess(InvitationLink):
    tipo: Literal["primeiro_acesso"]
    nome: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120)]
    senha: Annotated[SecretStr, Field(min_length=1, max_length=1000)]


class ExistingAccount(InvitationLink):
    tipo: Literal["conta_existente"]
    senha: Annotated[SecretStr, Field(min_length=1, max_length=1000)]


class InvitationAccepted(BaseModel):
    resultado: Literal["aceito"] = "aceito"


def _database(request: Request) -> Database:
    database = request.app.state.database
    if database is None:
        raise DatabaseUnavailable()
    return database


def _explain(state: State) -> HTTPException:
    status_code, detail = _CLOSED[state]
    return HTTPException(status_code, detail)


@router.post("/consulta")
async def view(link: InvitationLink, request: Request) -> InvitationPreview:
    """Mostra o convite sem gastá-lo. POST para o código não ir no endereço."""
    found = await preview(_database(request), link.codigo.get_secret_value())
    if found.state is not State.PENDING:
        raise _explain(found.state)
    return InvitationPreview(
        empresa=found.company,
        perfil=found.role,
        unidades=list(found.units),
        email=found.email,
        valido_ate=found.expires_at,
    )


@router.post("/aceite")
async def confirm(
    answer: Annotated[FirstAccess | ExistingAccount, Field(discriminator="tipo")], request: Request
) -> InvitationAccepted:
    name = answer.nome if isinstance(answer, FirstAccess) else None
    if name is not None and not name.isprintable():
        raise HTTPException(422, "O nome tem um caractere que não pode ser usado.")
    try:
        state = await accept(
            _database(request), answer.codigo.get_secret_value(), answer.senha.get_secret_value(), name
        )
    except PasswordRejected as exc:
        raise HTTPException(422, str(exc)) from None
    except TooManyAttempts as exc:
        raise HTTPException(429, str(exc), {"Retry-After": str(exc.seconds)}) from None
    except PasswordsBusy as exc:
        raise HTTPException(503, str(exc), {"Retry-After": "5"}) from None
    if state is not State.ACCEPTED:
        raise _explain(state)
    return InvitationAccepted()
