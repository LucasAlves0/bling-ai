from dataclasses import dataclass
from functools import partial

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from mcp.client.auth import AuthorizationCodeResult

from app.access.permissions import Permission
from app.bling_mcp import ConnectionView
from app.integrations.codes import SecretsUnavailable
from app.integrations.contracts import AccessState, ConnectionState, RemoteRevocation
from app.mcp_auth import AuthorizationDenied, Starter
from app.routers.guard import company_use, database_of, still_allowed

router = APIRouter()


@dataclass(frozen=True)
class ConnectionProblem:
    stage: str
    message: str


@dataclass(frozen=True)
class ConnectionAnswer:
    status: ConnectionState
    tools: list[str]
    error: ConnectionProblem | None
    # Só para a sessão que começou a conexão, enquanto falta a pessoa autorizar.
    authorization_url: str | None
    # False enquanto o Bling não disser, pela própria conexão, de que conta ela é.
    account_proven: bool
    # O que há guardado, mesmo durante uma tentativa nova.
    access: AccessState
    # Depois de desconectar: se o Bling confirmou que também desligou.
    remote_revocation: RemoteRevocation | None


@dataclass(frozen=True)
class DisconnectAnswer:
    remote_revocation: RemoteRevocation


def _answer(view: ConnectionView) -> ConnectionAnswer:
    error = view.error and ConnectionProblem(view.error.stage, view.error.shown)
    return ConnectionAnswer(
        view.state,
        view.tools,
        error,
        view.authorization_url,
        view.account_proven,
        view.access,
        view.remote_revocation,
    )


@router.post("/auth/bling/connect", status_code=202)
async def bling_connect(request: Request) -> dict[str, str]:
    """A tentativa fica presa a esta sessão: se ela acabar antes do fim, a conexão não vale."""
    settings, session = request.app.state.access, request.state.session
    allowed = partial(still_allowed, database_of(request), settings, session, Permission.MANAGE_BLING)
    connection = await company_use(request).connection(Permission.MANAGE_BLING)
    try:
        started = await connection.start(Starter(session.identity().mark, allowed))
    except SecretsUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    if not started:
        raise HTTPException(status_code=409, detail="Já existe uma conexão em andamento.")
    return {"status": ConnectionState.RUNNING}


@router.post("/auth/bling/cancel", status_code=204)
async def bling_cancel(request: Request) -> None:
    """Desiste da tentativa em andamento, mesmo que outra pessoa da administração a tenha começado."""
    connection = await company_use(request).connection(Permission.MANAGE_BLING)
    if not await connection.cancel():
        raise HTTPException(status_code=409, detail="Não há uma conexão em andamento.")


@router.post("/auth/bling/disconnect")
async def bling_disconnect(request: Request) -> DisconnectAnswer:
    """Aqui vale na hora, mesmo que o Bling não responda. A resposta diz se falta desligar também no Bling."""
    use = company_use(request)
    revocation = await (await use.connection(Permission.MANAGE_BLING)).disconnect()
    await use.require(Permission.MANAGE_BLING)  # já desligou; a resposta é que só vai a quem ainda administra
    if revocation is None:
        raise HTTPException(status_code=409, detail="A empresa não está conectada ao Bling.")
    return DisconnectAnswer(revocation)


@router.get("/auth/bling/status")
async def bling_status(request: Request, response: Response) -> ConnectionAnswer:
    response.headers["Cache-Control"] = "no-store"  # pode levar o endereço de autorização
    connection = await company_use(request).connection(Permission.MANAGE_BLING)
    return _answer(await connection.view(request.state.session.session_id))


@router.get("/auth/bling/tools")
async def bling_tools(request: Request, search: str | None = None):
    """Contratos das ferramentas lidos na última conexão; não consulta o Bling."""
    catalog = await (await company_use(request).connection(Permission.MANAGE_BLING)).catalog()
    if not catalog:
        raise HTTPException(
            status_code=409,
            detail="Nenhum catálogo carregado. Conecte por POST /auth/bling/connect.",
        )
    return [
        tool.model_dump(
            mode="json",
            include={"name", "description", "input_schema", "output_schema", "annotations"},
            exclude_none=True,
        )
        for tool in catalog
        if search is None or search.lower() in tool.name.lower()
    ]


@router.get("/auth/bling/callback")
async def bling_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    iss: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
):
    """Só leva o retorno à tentativa a que ele pertence, pelo state. Quem confere a pessoa é a tentativa.

    Este endereço é o registrado no Bling e pode ser outro que não o da página: o cookie não chega, nem faz falta.
    """
    # Os valores recebidos nunca voltam na resposta.
    if error is not None:
        outcome: AuthorizationCodeResult | Exception = AuthorizationDenied(error)
    elif code is None or state is None:
        raise HTTPException(status_code=400, detail="Parâmetros code e state são obrigatórios.")
    else:
        # O state só escolhe a tentativa; o SDK confere state e iss novamente.
        outcome = AuthorizationCodeResult(code=code, state=state, iss=iss)
    try:
        delivered = await request.app.state.bling.deliver(state, outcome)
    except SecretsUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    if not delivered:  # desconhecido, repetido ou de uma tentativa que acabou: a resposta não diz qual
        raise HTTPException(status_code=400, detail="Este retorno não corresponde a uma conexão em andamento.")
    # A página mostra o resultado. O código do Bling não fica no histórico desta aba.
    return RedirectResponse(f"{request.app.state.access.public_url}/", 303)
