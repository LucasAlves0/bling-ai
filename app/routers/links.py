"""Vínculos com o Bling e computadores autorizados, para quem administra, e o computador da própria pessoa."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from app.access import computers, links
from app.access.computers import Situation
from app.http_security import COMPUTER_COOKIE, SESSION_COOKIE
from app.routers.guard import database_of
from app.routers.sessions import explained
from app.routers.team import Done, UnitName, identity_of, team_refusals

router = APIRouter(tags=["vínculos"])

Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
_AGE = computers.AUTHORIZED_DAYS * 24 * 60 * 60


class ConnectionView(BaseModel):
    ativa: bool
    geracao: int = Field(description="Devolva ao confirmar um vínculo: ela recusa o que foi visto em outra conexão.")
    conta_comprovada: bool


class PlaceView(BaseModel):
    id: UUID
    codigo: str
    unidade: UnitName
    vale: bool = Field(description="Falso se a empresa conectou de novo e ninguém confirmou o vínculo depois.")
    confirmado_em: datetime


class PersonView(BaseModel):
    id: UUID
    tipo: links.PersonKind
    codigo: str
    id_pessoa: UUID
    pessoa: str
    vale: bool
    confirmado_em: datetime
    pode_alterar: bool


class Candidate(BaseModel):
    id: UUID
    nome: str


class LinksView(BaseModel):
    conexao: ConnectionView
    lojas: list[PlaceView]
    depositos: list[PlaceView]
    pessoas: list[PersonView]
    pode_ligar_lojas: bool
    unidades: list[UnitName]
    candidatos: list[Candidate] = Field(description="As pessoas ativas que quem pergunta pode ligar.")


class NewPlaceLink(BaseModel):
    codigo: Code
    id_unidade: UUID
    geracao: int


class NewPersonLink(BaseModel):
    tipo: links.PersonKind
    codigo: Code
    id_pessoa: UUID
    geracao: int


class ComputerLine(BaseModel):
    id: UUID
    id_pessoa: UUID
    pessoa: str
    nome: str
    situacao: Situation
    conferencia: str | None = Field(description="O número que o computador mostra, enquanto o pedido espera.")
    unidade: UnitName | None
    unidades: list[UnitName] = Field(description="Onde a pessoa atua.")
    vale_ate: datetime
    visto_em: datetime
    pode_alterar: bool


class Authorization(BaseModel):
    id_unidade: UUID


class ComputerRequest(BaseModel):
    nome: Annotated[str, StringConstraints(max_length=200)]


class ThisComputer(BaseModel):
    situacao: Situation
    nome: str | None = None
    conferencia: str | None = None
    unidade: str | None = None
    vale_ate: datetime | None = None


class ComputerRemoved(BaseModel):
    resultado: Literal["retirado", "nada_a_retirar"]


# --- vínculos -------------------------------------------------------------------------


def _unit(unit) -> UnitName:
    return UnitName(id=unit.id, nome=unit.name)


def _place(link: links.PlaceLink) -> PlaceView:
    return PlaceView(
        id=link.id,
        codigo=link.external_id,
        unidade=_unit(link.unit),
        vale=link.holds,
        confirmado_em=link.confirmed_at,
    )


@router.get("/equipe/vinculos")
async def read_links(request: Request) -> LinksView:
    with team_refusals():
        found = await links.list_links(database_of(request), identity_of(request))
    connection = found.connection
    return LinksView(
        conexao=ConnectionView(
            ativa=connection.active, geracao=connection.generation, conta_comprovada=connection.account_proven
        ),
        lojas=[_place(link) for link in found.stores],
        depositos=[_place(link) for link in found.deposits],
        pessoas=[
            PersonView(
                id=link.id,
                tipo=link.kind,
                codigo=link.external_id,
                id_pessoa=link.person_id,
                pessoa=link.person,
                vale=link.holds,
                confirmado_em=link.confirmed_at,
                pode_alterar=link.manageable,
            )
            for link in found.people
        ],
        pode_ligar_lojas=found.may_link_stores,
        unidades=[_unit(unit) for unit in found.units],
        candidatos=[Candidate(id=person, nome=name) for person, name in found.candidates],
    )


@router.post("/equipe/vinculos/lojas")
async def confirm_store(wanted: NewPlaceLink, request: Request) -> Done:
    """Liga uma loja do Bling a uma unidade, ou confirma de novo depois de uma nova conexão."""
    return await _confirm_place(request, links.PlaceKind.STORE, wanted)


@router.post("/equipe/vinculos/depositos")
async def confirm_deposit(wanted: NewPlaceLink, request: Request) -> Done:
    """Diz de qual unidade é o estoque de um depósito do Bling, ou confirma de novo."""
    return await _confirm_place(request, links.PlaceKind.DEPOSIT, wanted)


async def _confirm_place(request: Request, kind: links.PlaceKind, wanted: NewPlaceLink) -> Done:
    with team_refusals():
        await links.link_place(
            database_of(request), identity_of(request), kind, wanted.geracao, wanted.codigo, wanted.id_unidade
        )
    return Done()


@router.post("/equipe/vinculos/lojas/{id_vinculo}/remocao")
async def remove_store(id_vinculo: UUID, request: Request) -> Done:
    return await _remove_place(request, links.PlaceKind.STORE, id_vinculo)


@router.post("/equipe/vinculos/depositos/{id_vinculo}/remocao")
async def remove_deposit(id_vinculo: UUID, request: Request) -> Done:
    return await _remove_place(request, links.PlaceKind.DEPOSIT, id_vinculo)


async def _remove_place(request: Request, kind: links.PlaceKind, link: UUID) -> Done:
    with team_refusals():
        await links.unlink_place(database_of(request), identity_of(request), kind, link)
    return Done()


@router.post("/equipe/vinculos/pessoas")
async def confirm_person(wanted: NewPersonLink, request: Request) -> Done:
    """Liga um vendedor ou operador do Bling a uma pessoa, ou confirma de novo."""
    with team_refusals():
        await links.link_person(
            database_of(request), identity_of(request), wanted.geracao, wanted.tipo, wanted.codigo, wanted.id_pessoa
        )
    return Done()


@router.post("/equipe/vinculos/pessoas/{id_vinculo}/remocao")
async def remove_person(id_vinculo: UUID, request: Request) -> Done:
    with team_refusals():
        await links.unlink_person(database_of(request), identity_of(request), id_vinculo)
    return Done()


# --- computadores ---------------------------------------------------------------------


@router.get("/equipe/computadores")
async def read_computers(request: Request) -> list[ComputerLine]:
    with team_refusals():
        found = await computers.list_computers(database_of(request), identity_of(request))
    return [
        ComputerLine(
            id=computer.id,
            id_pessoa=computer.person_id,
            pessoa=computer.person,
            nome=computer.label,
            situacao=computer.situation,
            conferencia=computer.check_code,
            unidade=_unit(computer.unit) if computer.unit else None,
            unidades=[_unit(unit) for unit in computer.units],
            vale_ate=computer.expires_at,
            visto_em=computer.seen_at,
            pode_alterar=computer.manageable,
        )
        for computer in found
    ]


@router.post("/equipe/computadores/{id_computador}/autorizacao")
async def authorize(id_computador: UUID, wanted: Authorization, request: Request) -> Done:
    with team_refusals():
        await computers.authorize_computer(database_of(request), identity_of(request), id_computador, wanted.id_unidade)
    return Done()


@router.post("/equipe/computadores/{id_computador}/remocao")
async def remove(id_computador: UUID, request: Request) -> Done:
    """Recusa um pedido ou retira a autorização."""
    with team_refusals():
        await computers.remove_computer(database_of(request), identity_of(request), id_computador)
    return Done()


# --- este computador ------------------------------------------------------------------


async def _present(request: Request) -> computers.ThisComputer:
    with explained(refused_status=403):
        return await computers.present_computer(
            database_of(request),
            request.app.state.access,
            request.cookies.get(SESSION_COOKIE, ""),
            request.cookies.get(COMPUTER_COOKIE),
        )


def _view(found: computers.ThisComputer) -> ThisComputer:
    return ThisComputer(
        situacao=found.situation,
        nome=found.label,
        conferencia=found.check_code,
        unidade=found.unit,
        vale_ate=found.expires_at,
    )


@router.post("/sessao/computador")
async def present(request: Request) -> ThisComputer:
    """O que este computador é para quem está nele. POST porque prende o computador à sessão atual."""
    return _view(await _present(request))


@router.post("/sessao/computador/pedido")
async def ask(wanted: ComputerRequest, request: Request, response: Response) -> Done:
    """Pede a autorização deste computador. O código que o identifica vai só para o cookie."""
    with explained(refused_status=403), team_refusals():
        token = await computers.request_computer(
            database_of(request), request.app.state.access, request.cookies.get(SESSION_COOKIE, ""), wanted.nome
        )
    # Strict: só a própria página o usa. Dura mais que a sessão, e sozinho não abre nada.
    response.set_cookie(COMPUTER_COOKIE, token, max_age=_AGE, path="/", secure=True, httponly=True, samesite="strict")
    return Done()


@router.post("/sessao/computador/remocao")
async def leave(request: Request, response: Response) -> ComputerRemoved:
    """A própria pessoa retira este computador, ou desiste do pedido."""
    found = await _present(request)
    removed = False
    if found.id is not None:
        removed = await computers.leave_computer(database_of(request), identity_of(request), found.id)
    response.delete_cookie(COMPUTER_COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return ComputerRemoved(resultado="retirado" if removed else "nada_a_retirar")
