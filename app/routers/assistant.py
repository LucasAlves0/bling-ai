"""O assistente da empresa: quais modelos cada pessoa pode escolher, e o que o proprietário aprovou."""

from decimal import Decimal
from typing import Annotated, Literal, Self

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, StringConstraints, model_validator

from app.access.permissions import Role
from app.assistant import settings, usage
from app.assistant.catalog import CATALOG, Model, Status
from app.assistant.contracts import Capability
from app.assistant.routing import available, missing
from app.assistant.settings import Limits
from app.assistant.usage import Total
from app.routers.guard import AccessRefused, Reason, company_use, database_of
from app.routers.team import Done, identity_of, team_refusals
from app.websearch import settings as web
from app.websearch.settings import Mode, Used, WebPolicy

router = APIRouter(prefix="/assistente", tags=["assistente"])

ModelKey = Annotated[str, StringConstraints(pattern=r"^[a-z0-9.-]{1,60}$")]


class ModelView(BaseModel):
    id: str
    nome: str
    provedor: str
    simulado: bool
    le_imagens: bool


class Choice(ModelView):
    instavel: bool = Field(description="O provedor falhou há pouco e está descansando.")


class Absent(BaseModel):
    nome: str
    motivo: Literal["sem_provedor", "aposentado", "sem_preco"]


class Choices(BaseModel):
    ligado: bool
    anexos: bool = Field(description="Se esta instalação recebe e analisa arquivos.")
    internet: bool = Field(description="Se esta pessoa pode pedir uma pesquisa na internet agora.")
    modelos: list[Choice] = Field(description="Os aprovados e disponíveis agora, na ordem do modo automático.")
    indisponiveis: list[Absent] = Field(description="Os aprovados que este servidor não consegue usar.")


class KnownModel(ModelView):
    aprovado: bool
    instalado: bool = Field(description="false: falta a chave deste provedor no servidor.")


_NANO = 1_000_000_000
Dollars = Annotated[Decimal, Field(gt=0, le=10_000, decimal_places=4)]


class Budget(BaseModel):
    """Em dólares, pela tabela de preços do catálogo. O dia são as últimas 24 horas, e o mês, os últimos 30 dias."""

    por_pergunta: Dollars
    pessoa_por_dia: Dollars
    empresa_por_dia: Dollars
    empresa_por_mes: Dollars
    perguntas_por_minuto: int = Field(ge=1, le=60, description="De cada pessoa.")

    @model_validator(mode="after")
    def in_order(self) -> Self:
        if not self.por_pergunta <= self.pessoa_por_dia <= self.empresa_por_dia <= self.empresa_por_mes:
            raise ValueError("Cada limite precisa caber no seguinte.")
        return self

    def limits(self) -> Limits:
        amounts = (self.por_pergunta, self.pessoa_por_dia, self.empresa_por_dia, self.empresa_por_mes)
        return Limits(*(int(amount * _NANO) for amount in amounts), self.perguntas_por_minuto)


def dollars(nano: int) -> Decimal:
    return Decimal(nano) / _NANO


def _budget(limits: Limits | None) -> Budget | None:
    if limits is None:
        return None
    return Budget(
        por_pergunta=dollars(limits.question),
        pessoa_por_dia=dollars(limits.person_day),
        empresa_por_dia=dollars(limits.company_day),
        empresa_por_mes=dollars(limits.company_month),
        perguntas_por_minuto=limits.person_minute_calls,
    )


class SettingsView(BaseModel):
    versao: int
    ligado: bool
    reserva: bool = Field(description="Se outro modelo aprovado pode responder quando o primeiro recusa.")
    limites: Budget | None = Field(description="null: nada foi decidido, e o assistente não liga.")
    modelos: list[KnownModel] = Field(description="Os aprovados primeiro, na ordem. Depois, os outros.")


class NewSettings(BaseModel):
    versao: int = Field(ge=0, description="A que a página mostrava. Se mudou, nada é gravado.")
    ligado: bool
    reserva: bool
    limites: Budget | None = None
    modelos: list[ModelKey] = Field(max_length=10)


class Spent(BaseModel):
    nome: str | None
    chamadas: int
    recusadas: int = Field(description="O provedor recusou antes de gerar. Não contam.")
    sem_contagem: int = Field(description="Sem fim conhecido. Valem o máximo reservado.")
    contagem_invalida: int = Field(description="Das sem contagem, as que vieram com números que não fecham.")
    acima_da_reserva: int = Field(description="Gastaram mais do que o reservado. Contam inteiras.")
    estimado: Decimal = Field(description="Em dólares, pela tabela de preços. Não é a cobrança do provedor.")
    reservado: Decimal = Field(description="O máximo do que está em andamento ou ficou sem contagem.")
    tokens_entrada: int
    tokens_saida: int


class ConsumptionView(BaseModel):
    dia: Spent
    mes: Spent
    modelos: list[Spent]
    pessoas: list[Spent] = Field(description="As vinte que mais usaram em 30 dias.")
    limites: Budget | None


def _providers(request: Request) -> frozenset[str]:
    assistant = request.app.state.assistant
    return assistant.providers if assistant else frozenset()


def _searches(request: Request) -> bool:
    assistant = request.app.state.assistant
    return assistant is not None and assistant.searches


async def _may_search(request: Request) -> bool:
    access = await company_use(request).access()
    return (await web.read(database_of(request), identity_of(request))).lets(access.role)


def _view(model: Model) -> dict:
    return {
        "id": model.key,
        "nome": model.label,
        "provedor": model.provider,
        "simulado": model.simulated,
        "le_imagens": Capability.IMAGES in model.capabilities,
    }


@router.get("/modelos")
async def list_models(request: Request) -> Choices:
    policy = await settings.read(database_of(request), identity_of(request))
    providers = _providers(request)
    resting = request.app.state.assistant.resting if providers else ()
    found = available(CATALOG, providers, policy) if policy.enabled else ()
    return Choices(
        ligado=policy.enabled,
        anexos=request.app.state.attachments,
        internet=policy.enabled and _searches(request) and await _may_search(request),
        modelos=[Choice(**_view(one), instavel=one.provider in resting) for one in found],
        indisponiveis=[
            Absent(nome=one.label, motivo=why.value)
            for one, why in (missing(CATALOG, providers, policy) if policy.enabled else ())
        ],
    )


@router.get("/configuracao")
async def read_settings(request: Request) -> SettingsView:
    policy = await settings.read(database_of(request), identity_of(request))
    providers = _providers(request)
    approved = [CATALOG[key] for key in policy.models if key in CATALOG]
    # Um simulado só é oferecido onde ele existe: a demonstração e os testes.
    others = [
        one
        for one in CATALOG.values()
        if one not in approved and one.status is Status.ACTIVE and (not one.simulated or one.provider in providers)
    ]
    return SettingsView(
        versao=policy.version,
        ligado=policy.enabled,
        reserva=policy.fallback,
        limites=_budget(policy.limits),
        modelos=[
            KnownModel(**_view(one), aprovado=one in approved, instalado=one.provider in providers)
            for one in (*approved, *others)
        ],
    )


@router.post("/configuracao")
async def change_settings(wanted: NewSettings, request: Request) -> Done:
    """Aprova modelos e liga o assistente. Um modelo só recebe perguntas depois disto."""
    if len(set(wanted.modelos)) != len(wanted.modelos) or not set(wanted.modelos) <= set(CATALOG):
        raise AccessRefused(422, Reason.REJECTED, "A lista de modelos não é válida. Abra a tela de novo.")
    if wanted.ligado and not wanted.modelos:
        raise AccessRefused(422, Reason.REJECTED, "Aprove ao menos um modelo antes de ligar o assistente.")
    if wanted.ligado and wanted.limites is None:
        raise AccessRefused(422, Reason.REJECTED, "Defina os limites de uso antes de ligar o assistente.")
    with team_refusals():
        await settings.save(
            database_of(request),
            identity_of(request),
            wanted.versao,
            enabled=wanted.ligado,
            fallback=wanted.reserva,
            models=wanted.modelos,
            limits=wanted.limites.limits() if wanted.limites else None,
        )
    return Done()


class WebUsed(BaseModel):
    pesquisas: int
    sem_resposta: int = Field(description="O buscador não respondeu. Contam no limite.")
    repetidas: int = Field(description="Respondidas com o que já tinha sido lido há menos de uma hora.")
    custo: Decimal = Field(description="Em dólares. Zero com um buscador próprio.")


class WebView(BaseModel):
    versao: int
    instalada: bool = Field(description="false: falta o buscador no servidor, e nada é pesquisado.")
    modo: Mode
    perfis: list[Role] = Field(description="Quem pode pesquisar.")
    pessoa_por_dia: int
    empresa_por_dia: int
    dia: WebUsed
    mes: WebUsed


class NewWeb(BaseModel):
    versao: int = Field(ge=0, description="A que a página mostrava. Se mudou, nada é gravado.")
    modo: Mode
    perfis: list[Role] = Field(min_length=1, max_length=len(Role))
    pessoa_por_dia: int = Field(ge=1, le=5000)
    empresa_por_dia: int = Field(ge=1, le=5000)

    @model_validator(mode="after")
    def in_order(self) -> Self:
        if self.pessoa_por_dia > self.empresa_por_dia:
            raise ValueError("O limite de cada pessoa precisa caber no da empresa.")
        return self


def _web_used(found: Used) -> WebUsed:
    return WebUsed(
        pesquisas=found.searches, sem_resposta=found.failed, repetidas=found.cached, custo=dollars(found.cost)
    )


@router.get("/pesquisa")
async def read_web(request: Request) -> WebView:
    """O que foi decidido e quantas pesquisas saíram. O que foi pesquisado não aparece aqui nem no banco."""
    database, who = database_of(request), identity_of(request)
    policy = await web.read(database, who)
    with team_refusals():
        day, month = await web.used(database, who, usage.DAY), await web.used(database, who, usage.MONTH)
    return WebView(
        versao=policy.version,
        instalada=_searches(request),
        modo=policy.mode,
        perfis=list(policy.roles),
        pessoa_por_dia=policy.person_day,
        empresa_por_dia=policy.company_day,
        dia=_web_used(day),
        mes=_web_used(month),
    )


@router.post("/pesquisa")
async def change_web(wanted: NewWeb, request: Request) -> Done:
    if wanted.modo is not Mode.OFF and not _searches(request):
        raise AccessRefused(422, Reason.REJECTED, "Esta instalação ainda não tem um buscador configurado.")
    roles = tuple(one for one in Role if one in wanted.perfis)
    policy = WebPolicy(wanted.modo, roles, wanted.pessoa_por_dia, wanted.empresa_por_dia, wanted.versao)
    with team_refusals():
        await web.save(database_of(request), identity_of(request), policy)
    return Done()


def _spent(total: Total, name: str | None = None) -> Spent:
    return Spent(
        nome=name,
        chamadas=total.calls,
        recusadas=total.refused,
        sem_contagem=total.unknown,
        contagem_invalida=total.inconsistent,
        acima_da_reserva=total.over,
        estimado=dollars(total.estimated),
        reservado=dollars(total.held),
        tokens_entrada=total.input_tokens,
        tokens_saida=total.output_tokens,
    )


@router.get("/consumo")
async def read_consumption(request: Request) -> ConsumptionView:
    """Quanto o assistente usou. Nenhuma pergunta nem resposta aparece aqui."""
    database, who = database_of(request), identity_of(request)
    with team_refusals():
        found = await usage.consumption(database, who)
    policy = await settings.read(database, who)
    return ConsumptionView(
        dia=_spent(found.day),
        mes=_spent(found.month),
        modelos=[_spent(one, CATALOG[one.key].label if one.key in CATALOG else one.key) for one in found.models],
        pessoas=[_spent(one, one.key) for one in found.people],
        limites=_budget(policy.limits),
    )


@router.post("/desligamento")
async def turn_off(request: Request) -> Done:
    """Desliga na hora e interrompe o que estiver sendo escrito. Não pede a senha: contém um problema."""
    with team_refusals():
        await settings.turn_off(database_of(request), identity_of(request))
    return Done()
