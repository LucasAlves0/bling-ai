"""As regras de negócio da empresa: ver, editar o rascunho, simular, publicar e voltar a uma versão antiga."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import AwareDatetime, BaseModel, Field

from app.access.permissions import Permission
from app.bling_mcp import BlingReader
from app.business_rules import versions
from app.business_rules.policy import Policy, Problem, Resolution, StatusProblem, resolve
from app.routers.guard import AccessRefused, Reason, company_use, database_of
from app.routers.team import Done, identity_of, team_refusals
from app.sales_service import (
    Failure,
    IsoDate,
    QueryFailed,
    SalesTotalResponse,
    bling_errors,
    compute_totals,
    list_sales_statuses,
    only_valid_period,
)

router = APIRouter(prefix="/regras", tags=["regras de negócio"])

Use = Literal["entra", "fora", "cancelada", "aberta", "nao_citada"]


class RulesView(BaseModel):
    id: UUID | None = Field(description="null na regra inicial do Teseu.")
    numero: int
    regra: Policy
    publicada_em: datetime | None
    terminou_em: datetime | None
    publicada_por: str | None
    restaurada_da: int | None = Field(description="O número da versão de que esta foi copiada.")


class DraftView(BaseModel):
    id: UUID
    regra: Policy
    versao: datetime = Field(description="Devolva em cada mudança: ela recusa o que foi decidido sobre dados antigos.")
    editado_por: str | None
    restaurada_da: int | None


class RulesOverview(BaseModel):
    ativa: RulesView
    rascunho: DraftView | None
    historico: list[RulesView]
    pode_alterar: bool


class NewDraft(BaseModel):
    versao: AwareDatetime | None = Field(description="A do rascunho na tela; null se não havia nenhum.")
    regra: Policy


class SeenDraft(BaseModel):
    id: UUID
    versao: AwareDatetime


class Publication(SeenDraft):
    ativa: UUID | None = Field(description="A versão em vigor que a página mostrava; null para a regra inicial.")


class Restoration(BaseModel):
    versao: AwareDatetime | None


class Period(BaseModel):
    data_inicial: IsoDate
    data_final: IsoDate


class StatusUse(BaseModel):
    id: int
    nome: str
    uso: Use


class ProblemView(BaseModel):
    nome: str
    problema: Problem


class Simulation(BaseModel):
    """O mesmo período pelas duas regras, lido uma vez só. Nada é gravado."""

    situacoes: list[StatusUse]
    problemas: list[ProblemView]
    atual: SalesTotalResponse | None = Field(description="null se a regra em vigor não se aplica a esta conta.")
    rascunho: SalesTotalResponse | None = Field(description="null se falta saber quais situações somar.")


def _view(version: versions.RulesVersion) -> RulesView:
    return RulesView(
        id=version.id,
        numero=version.number,
        regra=version.policy,
        publicada_em=version.published_at,
        terminou_em=version.ended_at,
        publicada_por=version.published_by,
        restaurada_da=version.restored_from,
    )


@router.get("")
async def read(request: Request) -> RulesOverview:
    with team_refusals():
        found = await versions.read_rules(database_of(request), identity_of(request))
    draft = found.draft
    return RulesOverview(
        ativa=_view(found.active),
        rascunho=DraftView(
            id=draft.id,
            regra=draft.policy,
            versao=draft.version,
            editado_por=draft.edited_by,
            restaurada_da=draft.restored_from,
        )
        if draft
        else None,
        historico=[_view(version) for version in found.history],
        pode_alterar=found.may_change,
    )


@router.post("/rascunho")
async def save(wanted: NewDraft, request: Request) -> Done:
    with team_refusals():
        await versions.save_draft(database_of(request), identity_of(request), wanted.versao, wanted.regra)
    return Done()


@router.post("/rascunho/descarte")
async def discard(wanted: SeenDraft, request: Request) -> Done:
    with team_refusals():
        await versions.discard(database_of(request), identity_of(request), wanted.id, wanted.versao)
    return Done()


@router.post("/{id_versao}/restauracao")
async def restore(id_versao: UUID, wanted: Restoration, request: Request) -> Done:
    """Copia uma versão antiga para o rascunho. Ela só volta a valer depois de publicada de novo."""
    with team_refusals():
        await versions.restore(database_of(request), identity_of(request), wanted.versao, id_versao)
    return Done()


def _uses(resolution: Resolution, status_id: int) -> Use:
    if status_id in resolution.included:
        return "entra"
    if status_id in resolution.excluded:
        return "fora"
    if status_id in resolution.cancelled:
        return "cancelada"
    return "aberta" if status_id in resolution.open else "nao_citada"


@router.post("/rascunho/simulacao")
async def simulate(period: Period, request: Request) -> Simulation:
    """Aplica o rascunho e a regra em vigor aos mesmos pedidos de um período."""
    only_valid_period(period.data_inicial, period.data_final)
    use = company_use(request)
    with team_refusals():
        draft = await versions.read_draft(database_of(request), identity_of(request))
    active = await use.rules()

    async def compare(bling: BlingReader) -> Simulation:
        with bling_errors("Simulação das regras"):
            catalog = await list_sales_statuses(bling)
        found = resolve(draft.policy, catalog.statuses)
        rules = [active, versions.RulesVersion(draft.policy)]
        usable = [version for version in rules if not resolve(version.policy, catalog.statuses).blocking]
        totals = iter(
            await compute_totals(bling, period.data_inicial, period.data_final, usable, catalog) if usable else ()
        )
        current, proposed = (next(totals) if version in usable else None for version in rules)
        if proposed is not None:
            proposed.regra = None  # ainda não tem número: não é uma versão publicada
        return Simulation(
            situacoes=[StatusUse(**status, uso=_uses(found, status["id"])) for status in catalog.statuses],
            problemas=[ProblemView(nome=problem.nome, problema=problem.problema) for problem in found.problems],
            atual=current,
            rascunho=proposed,
        )

    return await use.run(Permission.VIEW_REVENUE, compare)


_PROBLEMS = {
    Problem.MISSING: "“{}” não existe na conta do Bling",
    Problem.AMBIGUOUS: "há mais de uma situação chamada “{}”, e é preciso escolher qual",
}


def describe_problems(problems: tuple[StatusProblem, ...]) -> str:
    return "; ".join(_PROBLEMS[problem.problema].format(problem.nome) for problem in problems)


@router.post("/rascunho/publicacao")
async def publish(wanted: Publication, request: Request) -> Done:
    """Passa a valer para as próximas consultas. Antes, todas as situações são procuradas na conta da empresa."""
    use = company_use(request)
    with team_refusals():
        draft = await versions.read_draft(database_of(request), identity_of(request))

    async def check(bling: BlingReader) -> Resolution:
        with bling_errors("Conferência das regras"):
            return resolve(draft.policy, (await list_sales_statuses(bling)).statuses)

    try:
        found = await use.run(Permission.VIEW_REVENUE, check)
    except QueryFailed as exc:
        if exc.kind is not Failure.RECONNECT:
            raise
        raise QueryFailed(Failure.RECONNECT, "Conecte ao Bling para conferir as situações antes de publicar.") from None
    if found.problems:
        raise AccessRefused(422, Reason.REJECTED, f"A regra não foi publicada: {describe_problems(found.problems)}.")
    with team_refusals():
        await versions.publish(database_of(request), identity_of(request), wanted.id, wanted.versao, wanted.ativa)
    return Done()
