from fastapi import APIRouter, HTTPException
from mcp.client.auth import AuthorizationCodeResult

from app import bling_mcp
from app.mcp_auth import AuthorizationDenied, Delivery, deliver_authorization, fail_authorization

router = APIRouter()


@router.post("/auth/bling/connect", status_code=202)
async def bling_connect():
    if not bling_mcp.start_connection():
        raise HTTPException(status_code=409, detail="Já existe uma conexão em andamento.")
    return {"status": "running"}


@router.get("/auth/bling/status")
async def bling_status():
    return bling_mcp.get_status()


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
    code: str | None = None,
    state: str | None = None,
    iss: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
):
    # Os valores recebidos nunca voltam na resposta.
    if error is not None:
        outcome = fail_authorization(state, AuthorizationDenied(error))
        if outcome is Delivery.NO_ATTEMPT:
            raise HTTPException(status_code=409, detail="Nenhuma autorização em andamento.")
        if outcome is Delivery.STATE_MISMATCH:
            raise HTTPException(status_code=400, detail="Retorno não corresponde à autorização em andamento.")
        raise HTTPException(status_code=400, detail="Autorização não concedida.")

    if code is None or state is None:
        raise HTTPException(status_code=400, detail="Parâmetros code e state são obrigatórios.")

    # Conferimos que o state pertence à tentativa ativa; o SDK valida state e iss novamente.
    outcome = deliver_authorization(AuthorizationCodeResult(code=code, state=state, iss=iss))
    if outcome is Delivery.NO_ATTEMPT:
        raise HTTPException(status_code=409, detail="Nenhuma autorização em andamento.")
    if outcome is Delivery.STATE_MISMATCH:
        raise HTTPException(status_code=400, detail="Retorno não corresponde à autorização em andamento.")

    return {"status": "authorization_received", "message": "Pode fechar esta aba."}
