"""A situação da integração, para quem a administra. Ler nunca fala com o Bling; verificar, sim, e só com um clique."""

from datetime import datetime

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from app.access.permissions import Permission
from app.bling_failures import recall_failure
from app.bling_mcp import BlingConnection, BlingReading, ConnectionView
from app.integrations.catalog import CAPABILITIES
from app.integrations.codes import Connector
from app.integrations.contracts import AccessState, ConnectionState, RemoteRevocation
from app.routers.guard import company_use
from app.sales_service import bling_errors

router = APIRouter()


class LastFailure(BaseModel):
    quando: datetime
    frase: str


class Contract(BaseModel):
    conferido_em: datetime | None = Field(description="Quando as ferramentas do Bling foram lidas pela última vez.")
    mudou_em: datetime | None
    paradas: list[str] = Field(description="O que não funciona até o Teseu ser ajustado.")


class ConnectorView(BaseModel):
    id: Connector
    disponivel: bool = Field(description="false: ainda não existe no Teseu.")
    acesso: AccessState | None = None
    tentativa: ConnectionState | None = None
    problema: str | None = Field(None, description="Por que a última tentativa de conectar não deu certo.")
    conectada_em: datetime | None = None
    terminou_em: datetime | None = None
    leitura: bool | None = Field(None, description="null: o Bling não informou as permissões do acesso.")
    escrita: bool | None = None
    conta_comprovada: bool = False
    revogacao: RemoteRevocation | None = None
    ultima_resposta: datetime | None = Field(None, description="A última resposta válida, e não a última tentativa.")
    ultima_falha: LastFailure | None = Field(None, description="Só se for mais recente do que a última resposta.")
    pausa_em: datetime | None = Field(None, description="A última vez em que o limite de consultas foi atingido.")
    duracao_ms: int | None = None
    tentativas: int | None = None
    contrato: Contract | None = None


class Integrations(BaseModel):
    conectores: list[ConnectorView]


def _bling(view: ConnectionView) -> ConnectorView:
    health, scopes = view.health, view.scopes
    failure = None
    if health.failure and (health.answered_at is None or health.failed_at > health.answered_at):
        failure = LastFailure(quando=health.failed_at, frase=recall_failure(health.failure).shown)
    return ConnectorView(
        id=Connector.BLING_MCP,
        disponivel=True,
        acesso=view.access,
        tentativa=view.state,
        problema=view.error.shown if view.error else None,
        conectada_em=view.connected_at,
        terminou_em=view.ended_at,
        leitura="bling:read" in scopes if scopes else None,
        escrita="bling:write" in scopes if scopes else None,
        conta_comprovada=view.account_proven,
        revogacao=view.remote_revocation,
        ultima_resposta=health.answered_at,
        ultima_falha=failure,
        pausa_em=health.limited_at,
        duracao_ms=None if health.seconds is None else round(health.seconds * 1000),
        tentativas=health.attempts,
        contrato=Contract(
            conferido_em=health.checked_at,
            mudou_em=health.changed_at,
            paradas=sorted({CAPABILITIES.get(name, "Outras consultas do Bling") for name in health.broken}),
        ),
    )


async def _answer(connection: BlingConnection, response: Response) -> Integrations:
    response.headers["Cache-Control"] = "no-store"
    return Integrations(
        conectores=[_bling(await connection.view()), ConnectorView(id=Connector.BLING_REST, disponivel=False)]
    )


@router.get("/integracoes")
async def list_integrations(request: Request, response: Response) -> Integrations:
    return await _answer(await company_use(request).connection(Permission.MANAGE_BLING), response)


@router.post("/integracoes/bling/verificacao")
async def verify_bling(request: Request, response: Response) -> Integrations:
    """Fala com o Bling agora e confere os contratos, sem consultar nenhum pedido."""
    use = company_use(request)

    async def verify(reading: BlingReading) -> None:
        with bling_errors("Verificação da integração"):
            await reading.verify()

    await use.run(Permission.MANAGE_BLING, verify)
    # Só depois de `run` conferir de novo: quem saiu durante a verificação não recebe a situação da empresa.
    return await _answer(await use.connection(Permission.MANAGE_BLING), response)
