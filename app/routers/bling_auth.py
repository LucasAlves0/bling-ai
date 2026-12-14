import asyncio
import secrets

from fastapi import APIRouter, HTTPException
from mcp.client.auth import AuthorizationCodeResult, OAuthFlowError

from app.mcp_auth import (
    begin_authorization,
    deliver_authorization,
    fail_authorization,
    wait_for_authorization,
)

router = APIRouter()


@router.get("/auth/bling/callback")
async def bling_callback(
    code: str | None = None,
    state: str | None = None,
    iss: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
):
    if error is not None:
        if not fail_authorization(OAuthFlowError(f"Autorização recusada pelo provedor: {error}")):
            raise HTTPException(status_code=409, detail="Nenhuma autorização em andamento.")
        raise HTTPException(status_code=400, detail="Autorização não concedida.")

    if code is None or state is None:
        raise HTTPException(status_code=400, detail="Parâmetros code e state são obrigatórios.")

    # O state e o iss são validados pelo SDK; aqui apenas repassamos os valores.
    if not deliver_authorization(AuthorizationCodeResult(code=code, state=state, iss=iss)):
        raise HTTPException(status_code=409, detail="Nenhuma autorização em andamento.")

    return {"status": "authorization_received", "message": "Pode fechar esta aba."}


# --- Rota TEMPORÁRIA de teste local. Remover ao ligar o fluxo real do SDK. ---

_dev_tasks: set[asyncio.Task] = set()


async def _simular_sdk(state_esperado: str, timeout: float) -> None:
    try:
        result = await wait_for_authorization(timeout)
        confere = result.state is not None and secrets.compare_digest(result.state, state_esperado)
        print(
            f"[teste OAuth] recebido: code presente={bool(result.code)}, "
            f"state confere={confere}, iss presente={result.iss is not None}"
        )
    except OAuthFlowError as exc:
        print(f"[teste OAuth] falhou: {exc}")


@router.post("/auth/bling/dev/aguardar")
async def dev_aguardar(state_esperado: str, timeout: float = 30):
    try:
        begin_authorization()
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    task = asyncio.create_task(_simular_sdk(state_esperado, timeout))
    _dev_tasks.add(task)
    task.add_done_callback(_dev_tasks.discard)
    return {"status": "waiting"}
