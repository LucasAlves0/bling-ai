"""Os alertas de quem acompanha a loja, e as regras que os criam. Nada aqui envia mensagem para fora do Teseu."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Self

from fastapi import APIRouter, Request
from pydantic import AwareDatetime, BaseModel, Field, StringConstraints, model_validator

from app.access.permissions import Role
from app.insights import alerts
from app.insights.alerts import Content, Kind, Priority, Version
from app.routers.guard import database_of
from app.routers.team import Done, identity_of, team_refusals

router = APIRouter(prefix="/painel/alertas", tags=["painel"])

KINDS = {
    "nova_venda": Kind.NEW_SALE,
    "cancelamento": Kind.CANCELLED,
    "valor_alto": Kind.HIGH_VALUE,
    "pedido_parado": Kind.STALLED,
}
KindName = Literal["nova_venda", "cancelamento", "valor_alto", "pedido_parado"]
PRIORITIES = {"normal": Priority.NORMAL, "alta": Priority.HIGH}
ROLES = {"proprietario": Role.OWNER, "administrador": Role.ADMIN, "gerente": Role.MANAGER}
RoleName = Literal["proprietario", "administrador", "gerente"]

# O que foi pedido e ainda não tem de onde sair. Só estes tipos ficam bloqueados.
BLOCKED = {
    "Estoque baixo": "Nenhuma consulta de estoque foi comprovada no Bling real.",
    "Meta": "Nenhuma política de metas foi definida pelo proprietário.",
    "Queda de vendas": "Falta definir com o que comparar: horário da loja, feriados e um histórico completo.",
    "Horário do dia": "O fuso e o horário da loja ainda não foram decididos. Use a data de fim da regra.",
}


def _name(names: dict, value) -> str:
    return next(name for name, known in names.items() if known is value)


class AlertView(BaseModel):
    id: uuid.UUID
    tipo: str
    titulo: str
    alta: bool
    venda: uuid.UUID
    numero: str | None
    total: Decimal | None
    unidade: str | None
    aconteceu_em: datetime
    criado_em: datetime
    outros: int = Field(description="Quantas outras vendas se encaixaram durante o intervalo da regra.")
    visto: bool


class AlertsView(BaseModel):
    ligados: bool
    alertas: list[AlertView]
    retidos: int = Field(description="Passaram do limite por hora da empresa e não são listados um a um.")


class Seen(BaseModel):
    ids: list[uuid.UUID] = Field(max_length=200)


class RuleContent(BaseModel):
    tipo: KindName
    titulo: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    unidade: uuid.UUID | None = None
    valor_minimo: Annotated[Decimal, Field(gt=0, le=10_000_000, decimal_places=2)] | None = None
    minutos: Annotated[int, Field(ge=5, le=1440)] | None = None
    para: Annotated[list[RoleName], Field(min_length=1, max_length=3)]
    prioridade: Literal["normal", "alta"] = "normal"
    intervalo_minutos: Annotated[int, Field(ge=0, le=1440)] = 15
    termina_em: AwareDatetime | None = None

    @model_validator(mode="after")
    def only_its_own_limit(self) -> Self:
        if (self.tipo == "valor_alto") != (self.valor_minimo is not None):
            raise ValueError("O valor mínimo é só do alerta de valor alto, e ele precisa de um.")
        if (self.tipo == "pedido_parado") != (self.minutos is not None):
            raise ValueError("O tempo parado é só do alerta de pedido parado, e ele precisa de um.")
        return self


class NewRule(RuleContent):
    regra: uuid.UUID | None = Field(None, description="null: uma regra nova. Senão, outra versão desta.")


class VersionView(RuleContent):
    id: uuid.UUID
    numero: int
    unidade_nome: str | None
    simulada: bool
    em_vigor_desde: datetime | None


class RuleView(BaseModel):
    regra: uuid.UUID
    atual: VersionView
    em_vigor: VersionView | None = Field(description="null: a regra está parada.")


class RulesView(BaseModel):
    ligados: bool
    regras: list[RuleView]
    bloqueados: dict[str, str]


class Chosen(BaseModel):
    versao: uuid.UUID


class Switch(BaseModel):
    ligados: bool


class Made(BaseModel):
    versao: uuid.UUID


class SimulationView(BaseModel):
    dias: int
    encontradas: int
    no_dia_mais_cheio: int
    sem_confirmacao: int = Field(description="Vendas em dúvida nunca viram alerta.")
    exemplos: list[str]
    natureza: Literal["estimativa"] = "estimativa"


def _version(one: Version) -> VersionView:
    content = one.content
    return VersionView(
        id=one.id,
        numero=one.number,
        tipo=_name(KINDS, content.kind),
        titulo=content.title,
        unidade=content.unit,
        unidade_nome=one.unit_name,
        valor_minimo=content.amount and content.amount.quantize(Decimal("0.01")),
        minutos=content.minutes,
        para=[_name(ROLES, role) for role in content.roles],
        prioridade=_name(PRIORITIES, content.priority),
        intervalo_minutos=content.cooldown_minutes,
        termina_em=content.ends_at,
        simulada=one.simulated,
        em_vigor_desde=one.active_since,
    )


@router.get("")
async def list_alerts(request: Request) -> AlertsView:
    """Os alertas que valem agora para esta pessoa. Tudo é conferido de novo a cada leitura."""
    database, who = database_of(request), identity_of(request)
    with team_refusals():
        found, on = await alerts.read_mine(database, who), await alerts.is_on(database, who)
    return AlertsView(
        ligados=on,
        retidos=sum(one.more + 1 for one in found if one.held),  # uma linha só, com a quantidade
        alertas=[
            AlertView(
                id=one.id,
                tipo=_name(KINDS, Kind(one.kind)),
                titulo=one.title,
                alta=one.priority == Priority.HIGH,
                venda=one.sale,
                numero=one.sale_number,
                total=one.total,
                unidade=one.unit_name,
                aconteceu_em=one.happened_at,
                criado_em=one.created_at,
                outros=one.more,
                visto=one.seen_at is not None,
            )
            for one in found
            if not one.held
        ],
    )


@router.post("/vistos")
async def mark_seen(wanted: Seen, request: Request) -> Done:
    with team_refusals():
        await alerts.mark_seen(database_of(request), identity_of(request), wanted.ids)
    return Done()


@router.get("/regras")
async def list_rules(request: Request) -> RulesView:
    database, who = database_of(request), identity_of(request)
    with team_refusals():
        found, on = await alerts.read_rules(database, who), await alerts.is_on(database, who)
    return RulesView(
        ligados=on,
        regras=[
            RuleView(regra=one.rule, atual=_version(one.newest), em_vigor=one.active and _version(one.active))
            for one in found
        ],
        bloqueados=BLOCKED,
    )


@router.post("/regras")
async def save_rule(wanted: NewRule, request: Request) -> Made:
    """Grava uma versão nova, parada. Ela só vale depois de simulada e ativada."""
    content = Content(
        KINDS[wanted.tipo],
        wanted.titulo,
        wanted.unidade,
        wanted.valor_minimo,
        wanted.minutos,
        tuple(dict.fromkeys(ROLES[one] for one in wanted.para)),
        PRIORITIES[wanted.prioridade],
        wanted.intervalo_minutos,
        wanted.termina_em,
    )
    with team_refusals():
        return Made(versao=await alerts.save(database_of(request), identity_of(request), wanted.regra, content))


@router.post("/regras/simulacao")
async def simulate(wanted: Chosen, request: Request) -> SimulationView:
    """Quantas vendas dos últimos dias se encaixam, como estão hoje. Nenhum alerta é criado."""
    with team_refusals():
        found = await alerts.simulate(database_of(request), identity_of(request), wanted.versao)
    return SimulationView(
        dias=alerts.SIMULATED_DAYS,
        encontradas=found.found,
        no_dia_mais_cheio=found.busiest_day,
        sem_confirmacao=found.doubtful,
        exemplos=list(found.numbers),
    )


@router.post("/regras/ativacao")
async def activate(wanted: Chosen, request: Request) -> Done:
    """Vale só para o que acontecer daqui em diante."""
    with team_refusals():
        await alerts.activate(database_of(request), identity_of(request), wanted.versao)
    return Done()


@router.post("/regras/{id_regra}/pausa")
async def pause(id_regra: uuid.UUID, request: Request) -> Done:
    with team_refusals():
        await alerts.stop(database_of(request), identity_of(request), id_regra, archive=False)
    return Done()


@router.post("/regras/{id_regra}/arquivamento")
async def archive(id_regra: uuid.UUID, request: Request) -> Done:
    with team_refusals():
        await alerts.stop(database_of(request), identity_of(request), id_regra, archive=True)
    return Done()


@router.post("/ligacao")
async def switch(wanted: Switch, request: Request) -> Done:
    """Liga ou desliga todos os alertas da empresa. Religar não traz de volta os antigos."""
    with team_refusals():
        await alerts.switch(database_of(request), identity_of(request), wanted.ligados)
    return Done()
