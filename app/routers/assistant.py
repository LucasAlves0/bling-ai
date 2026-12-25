"""O assistente da empresa: quais modelos cada pessoa pode escolher, e o que o proprietário aprovou."""

from typing import Annotated

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, StringConstraints

from app.assistant import settings
from app.assistant.catalog import CATALOG, Model, Status
from app.assistant.contracts import Capability
from app.assistant.routing import available
from app.routers.guard import AccessRefused, Reason, database_of
from app.routers.team import Done, identity_of, team_refusals

router = APIRouter(prefix="/assistente", tags=["assistente"])

ModelKey = Annotated[str, StringConstraints(pattern=r"^[a-z0-9.-]{1,60}$")]


class ModelView(BaseModel):
    id: str
    nome: str
    provedor: str
    simulado: bool
    le_imagens: bool


class Choices(BaseModel):
    ligado: bool
    modelos: list[ModelView] = Field(description="Os aprovados e disponíveis agora, na ordem do modo automático.")


class KnownModel(ModelView):
    aprovado: bool
    instalado: bool = Field(description="false: falta a chave deste provedor no servidor.")


class SettingsView(BaseModel):
    versao: int
    ligado: bool
    reserva: bool = Field(description="Se outro modelo aprovado pode responder quando o primeiro recusa.")
    modelos: list[KnownModel] = Field(description="Os aprovados primeiro, na ordem. Depois, os outros.")


class NewSettings(BaseModel):
    versao: int = Field(ge=0, description="A que a página mostrava. Se mudou, nada é gravado.")
    ligado: bool
    reserva: bool
    modelos: list[ModelKey] = Field(max_length=10)


def _providers(request: Request) -> frozenset[str]:
    assistant = request.app.state.assistant
    return assistant.providers if assistant else frozenset()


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
    found = available(CATALOG, _providers(request), policy) if policy.enabled else ()
    return Choices(ligado=policy.enabled, modelos=[ModelView(**_view(one)) for one in found])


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
    with team_refusals():
        await settings.save(
            database_of(request),
            identity_of(request),
            wanted.versao,
            enabled=wanted.ligado,
            fallback=wanted.reserva,
            models=wanted.modelos,
        )
    return Done()


@router.post("/desligamento")
async def turn_off(request: Request) -> Done:
    """Desliga na hora e interrompe o que estiver sendo escrito. Não pede a senha: contém um problema."""
    with team_refusals():
        await settings.turn_off(database_of(request), identity_of(request))
    return Done()
