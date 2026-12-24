from functools import partial

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from mcp.client.auth import AuthorizationCodeResult

from app import bling_mcp
from app.access.permissions import Permission
from app.mcp_auth import AuthorizationDenied, Delivery, deliver_authorization, fail_authorization
from app.routers.guard import database_of, still_allowed

router = APIRouter()


@router.post("/auth/bling/connect", status_code=202)
async def bling_connect(request: Request):
    """A tentativa fica presa a esta sessão: se ela acabar antes do fim, a conexão não vale."""
    settings, session = request.app.state.access, request.state.session
    allowed = partial(still_allowed, database_of(request), settings, session, Permission.MANAGE_BLING)
    if not await bling_mcp.start_connection(allowed):
        raise HTTPException(status_code=409, detail="Já existe uma conexão em andamento.")
    return {"status": "running"}


@router.get("/auth/bling/status")
async def bling_status():
    current = await bling_mcp.current_status()
    error = current.error and {"stage": current.error.stage, "message": current.error.shown}
    return {"status": current.status, "tools": current.tools, "error": error}


@router.get("/auth/bling/tools")
async def bling_tools(search: str | None = None):
    """Contratos das ferramentas lidos na última conexão; não consulta o Bling."""
    catalog = bling_mcp.get_catalog()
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
    """Só leva o retorno à tentativa a que ele pertence. Quem confere a pessoa é a tentativa.

    Este endereço é o registrado no Bling, em 127.0.0.1. O cookie não chega aqui, e não faz falta.
    """
    # Os valores recebidos nunca voltam na resposta.
    if error is not None:
        outcome = fail_authorization(state, AuthorizationDenied(error))
        if outcome is Delivery.NO_ATTEMPT:
            raise HTTPException(status_code=409, detail="Nenhuma autorização em andamento.")
        if outcome is Delivery.STATE_MISMATCH:
            raise HTTPException(status_code=400, detail="Retorno não corresponde à autorização em andamento.")
        return _back_to_the_page(request)

    if code is None or state is None:
        raise HTTPException(status_code=400, detail="Parâmetros code e state são obrigatórios.")

    # Conferimos que o state pertence à tentativa ativa; o SDK valida state e iss novamente.
    outcome = deliver_authorization(AuthorizationCodeResult(code=code, state=state, iss=iss))
    if outcome is Delivery.NO_ATTEMPT:
        raise HTTPException(status_code=409, detail="Nenhuma autorização em andamento.")
    if outcome is Delivery.STATE_MISMATCH:
        raise HTTPException(status_code=400, detail="Retorno não corresponde à autorização em andamento.")

    return _back_to_the_page(request)


def _back_to_the_page(request: Request) -> RedirectResponse:
    """A página mostra o resultado. O código do Bling não fica no histórico desta aba."""
    return RedirectResponse(f"{request.app.state.access.public_url}/", 303)
