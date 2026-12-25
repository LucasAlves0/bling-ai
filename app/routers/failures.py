"""Uma consulta que falhou, como resposta HTTP. Vale para todas as rotas, sem cada uma repetir a tradução."""

from fastapi import Request
from fastapi.responses import JSONResponse

from app.sales_service import Failure, QueryFailed

_STATUS = {
    Failure.INVALID: 422,
    Failure.RECONNECT: 409,
    Failure.MISSING: 404,
    Failure.BLING: 502,
    Failure.TIMEOUT: 504,
    Failure.UNAVAILABLE: 503,
}


async def explain_failed_query(_: Request, exc: QueryFailed) -> JSONResponse:
    headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
    return JSONResponse({"detail": exc.shown}, _STATUS[exc.kind], headers)
