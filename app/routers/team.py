"""Gestão de acesso: pessoas, convites, unidades e a trilha administrativa da empresa escolhida.

A empresa vem sempre da sessão. Um identificador de outra empresa recebe a mesma resposta que um inexistente.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import AwareDatetime, BaseModel, Field, StringConstraints

from app.access import team, trail, units
from app.access.accounts import InvalidEmail
from app.access.actions import Action
from app.access.audit import Outcome
from app.access.context import ContextOver, Identity
from app.access.invitations import Delivery, InvitationRefused, State, cancel, issue, list_pending, reissue
from app.access.permissions import Access, AccessDenied, Permission, Role
from app.routers.guard import AccessRefused, Reason, database_of

router = APIRouter(prefix="/equipe", tags=["equipe"])

UnitIds = Annotated[list[UUID], Field(max_length=100)]


class UnitName(BaseModel):
    id: UUID
    nome: str


class Person(BaseModel):
    id: UUID
    nome: str
    email: str | None = Field(description="null se a pessoa trocou de endereço depois de sair.")
    perfil: Role
    ativa: bool
    unidades: list[UnitName]
    custos: bool
    curadoria: bool
    desde: datetime = Field(description="A última mudança de perfil ou de situação.")
    versao: datetime = Field(description="Devolva em cada mudança: ela recusa o que foi decidido sobre dados antigos.")
    pode_alterar: bool


class Powers(BaseModel):
    """O que quem pergunta pode fazer. O servidor confere de novo em cada mudança."""

    perfis: list[Role]
    custos: bool
    curadoria: bool


class PeopleFilter(BaseModel):
    busca: Annotated[str, Field("", max_length=120, pattern=r"^[^\x00-\x1f]*$")]
    situacao: team.Situation | None = None
    perfil: Role | None = None
    unidade: UUID | None = None
    pagina: Annotated[int, Field(1, ge=1, le=10_000)]


class People(BaseModel):
    pessoas: list[Person]
    total: int
    pagina: int
    paginas: int
    concede: Powers


class Version(BaseModel):
    versao: AwareDatetime


class AccessChange(Version):
    perfil: Role
    unidades: UnitIds
    custos: bool
    curadoria: bool


class SessionsClosed(BaseModel):
    encerradas: int


class Done(BaseModel):
    resultado: Literal["feito"] = "feito"


class NewInvitation(BaseModel):
    email: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=254)]
    perfil: Role
    unidades: UnitIds = []


class InvitationSent(BaseModel):
    """Sem o link: ele vai só para o e-mail convidado."""

    id: UUID
    valido_ate: datetime


class PendingInvitation(InvitationSent):
    email: str
    perfil: Role
    unidades: str
    situacao: State
    envio: Delivery | None


class UnitLine(UnitName):
    ativa: bool
    pessoas: int
    so_aqui: list[str] = Field(description="Quem ficaria sem nenhuma unidade se esta fosse desativada.")
    versao: datetime


class NewUnit(BaseModel):
    nome: Annotated[str, Field(max_length=200)]


class UnitRename(NewUnit, Version):
    pass


class Event(BaseModel):
    id: UUID
    quando: datetime
    acao: Action
    resultado: Outcome
    pessoa: str | None = Field(description="Vazio para um comando local, sem pessoa.")
    alvo: str | None = Field(description="Vazio se quem pergunta não puder vê-lo.")
    correlacao: UUID


class Trail(BaseModel):
    registros: list[Event]
    continua: bool


@contextmanager
def team_refusals() -> Iterator[None]:
    try:
        yield
    except ContextOver:
        raise  # não é uma permissão que falta: a sessão mudou de empresa no meio do pedido
    except AccessDenied as exc:
        raise AccessRefused(403, Reason.NOT_ALLOWED, str(exc)) from None
    except team.TeamChanged as exc:
        raise AccessRefused(409, Reason.CONFLICT, str(exc)) from None
    except (team.TeamRefused, InvitationRefused, InvalidEmail) as exc:
        raise AccessRefused(422, Reason.REJECTED, str(exc)) from None


def identity_of(request: Request) -> Identity:
    return request.state.session.identity()


def _person(member: team.Member) -> Person:
    return Person(
        id=member.id,
        nome=member.name,
        email=member.email,
        perfil=member.role,
        ativa=member.active,
        unidades=[UnitName(id=unit.id, nome=unit.name) for unit in member.units],
        custos=member.costs,
        curadoria=member.curation,
        desde=member.since,
        versao=member.version,
        pode_alterar=member.manageable,
    )


def _powers(access: Access) -> Powers:
    return Powers(
        perfis=[role for role in Role if access.manages(role)],
        custos=access.may_grant(Permission.VIEW_COSTS),
        curadoria=access.may_grant(Permission.CURATE),
    )


# --- pessoas --------------------------------------------------------------------------


@router.post("/pessoas/consulta")
async def people(wanted: PeopleFilter, request: Request) -> People:
    """POST para o nome ou o e-mail procurado não ir no endereço, que fica em logs e no histórico."""
    with team_refusals():
        found, total, access = await team.list_people(
            database_of(request),
            identity_of(request),
            search=wanted.busca,
            situation=wanted.situacao,
            role=wanted.perfil,
            unit=wanted.unidade,
            page=wanted.pagina,
        )
    return People(
        pessoas=[_person(member) for member in found],
        total=total,
        pagina=wanted.pagina,
        paginas=max(1, -(-total // team.PAGE)),
        concede=_powers(access),
    )


@router.get("/pessoas/{id_pessoa}")
async def person(id_pessoa: UUID, request: Request) -> Person:
    with team_refusals():
        return _person(await team.get_person(database_of(request), identity_of(request), id_pessoa))


@router.post("/pessoas/{id_pessoa}/acesso")
async def change(id_pessoa: UUID, wanted: AccessChange, request: Request) -> Person:
    """O acesso inteiro, como deve ficar. Um perfil diferente encerra as sessões da pessoa nesta empresa."""
    desired = team.Desired(wanted.perfil, frozenset(wanted.unidades), wanted.custos, wanted.curadoria)
    with team_refusals():
        return _person(
            await team.change_access(database_of(request), identity_of(request), id_pessoa, wanted.versao, desired)
        )


@router.post("/pessoas/{id_pessoa}/desligamento")
async def dismiss(id_pessoa: UUID, seen: Version, request: Request) -> Done:
    """Só nesta empresa. A volta exige um convite novo."""
    with team_refusals():
        await team.dismiss(database_of(request), identity_of(request), id_pessoa, seen.versao)
    return Done()


@router.post("/pessoas/{id_pessoa}/sessoes/encerramento")
async def end_sessions(id_pessoa: UUID, request: Request) -> SessionsClosed:
    settings = request.app.state.access
    with team_refusals():
        return SessionsClosed(
            encerradas=await team.close_sessions(database_of(request), identity_of(request), settings, id_pessoa)
        )


# --- convites -------------------------------------------------------------------------


@router.get("/convites")
async def invitations(request: Request) -> list[PendingInvitation]:
    """Os que ainda ocupam um lugar, com a situação de agora. Os encerrados estão na trilha."""
    with team_refusals():
        rows = await list_pending(database_of(request), identity_of(request))
    return [
        PendingInvitation(
            id=row.id,
            email=row.email,
            perfil=row.role,
            unidades=row.units or "",
            valido_ate=row.expires_at,
            situacao=row.state,
            envio=row.delivery,
        )
        for row in rows
    ]


def _lifetime(request: Request) -> timedelta:
    return timedelta(hours=request.app.state.access.invitation_hours)


@router.post("/convites", status_code=201)
async def invite(wanted: NewInvitation, request: Request) -> InvitationSent:
    with team_refusals():
        sent = await issue(
            database_of(request), identity_of(request), wanted.email, wanted.perfil, wanted.unidades, _lifetime(request)
        )
    return InvitationSent(id=sent.id, valido_ate=sent.expires_at)


@router.post("/convites/{id_convite}/reenvio")
async def send_again(id_convite: UUID, request: Request) -> InvitationSent:
    """Um link novo, com o mesmo perfil e as mesmas unidades. O anterior deixa de valer."""
    with team_refusals():
        sent = await reissue(database_of(request), identity_of(request), id_convite, _lifetime(request))
    return InvitationSent(id=sent.id, valido_ate=sent.expires_at)


@router.post("/convites/{id_convite}/cancelamento")
async def withdraw(id_convite: UUID, request: Request) -> Done:
    with team_refusals():
        await cancel(database_of(request), identity_of(request), id_convite)
    return Done()


# --- unidades -------------------------------------------------------------------------


@router.get("/unidades")
async def all_units(request: Request) -> list[UnitLine]:
    with team_refusals():
        found = await units.list_units(database_of(request), identity_of(request))
    return [
        UnitLine(
            id=unit.id,
            nome=unit.name,
            ativa=unit.active,
            pessoas=unit.people,
            so_aqui=list(unit.only_here),
            versao=unit.version,
        )
        for unit in found
    ]


@router.post("/unidades", status_code=201)
async def add_unit(wanted: NewUnit, request: Request) -> UnitName:
    with team_refusals():
        created = await units.create_unit(database_of(request), identity_of(request), wanted.nome)
    return UnitName(id=created, nome=wanted.nome.strip())


@router.post("/unidades/{id_unidade}/nome")
async def rename(id_unidade: UUID, wanted: UnitRename, request: Request) -> Done:
    with team_refusals():
        await units.rename_unit(database_of(request), identity_of(request), id_unidade, wanted.versao, wanted.nome)
    return Done()


@router.post("/unidades/{id_unidade}/desativacao")
async def deactivate(id_unidade: UUID, seen: Version, request: Request) -> Done:
    with team_refusals():
        await units.deactivate_unit(database_of(request), identity_of(request), id_unidade, seen.versao)
    return Done()


# --- trilha ---------------------------------------------------------------------------


@router.get("/auditoria")
async def audit(
    request: Request,
    de: AwareDatetime | None = None,
    ate: Annotated[AwareDatetime | None, Query(description="Não incluído.")] = None,
    acao: Action | None = None,
    resultado: Outcome | None = None,
    antes: Annotated[UUID | None, Query(description="O último registro já recebido.")] = None,
) -> Trail:
    with team_refusals():
        rows, more = await trail.list_events(
            database_of(request),
            identity_of(request),
            since=de,
            until=ate,
            action=acao,
            outcome=resultado,
            before=antes,
        )
    return Trail(
        registros=[
            Event(
                id=row.id,
                quando=row.occurred_at,
                acao=row.action,
                resultado=row.outcome,
                pessoa=row.actor,
                alvo=row.target,
                correlacao=row.correlation_id,
            )
            for row in rows
        ],
        continua=more,
    )
