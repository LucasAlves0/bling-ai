"""Por onde o Bling avisa que uma venda mudou. Não é uma rota da página: quem a chama prova quem é pela assinatura."""

import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from starlette.responses import Response

from app.integrations.codes import SecretsUnavailable
from app.pos.events import SIGNATURE_HEADER, InvalidEvent, IrrelevantEvent
from app.pos.intake import NotAccepted, NotFromBling, receive
from app.routers.guard import database_of

logger = logging.getLogger("uvicorn.error")
router = APIRouter(tags=["eventos"])


@router.post("/eventos/bling/{origem}", status_code=204, include_in_schema=False)
async def receive_bling_event(origem: UUID, request: Request) -> Response:
    """204 só com o aviso gravado, ou se ele já estava. Uma falha daqui responde 5xx, e o Bling envia de novo."""
    if not request.app.state.pos.events:
        raise HTTPException(404)
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(415)
    body = await request.body()  # os bytes como chegaram: é sobre eles que a assinatura foi feita
    try:
        await receive(
            database_of(request), request.app.state.bling_keys, origem, body, request.headers.get(SIGNATURE_HEADER)
        )
    except NotFromBling:
        raise HTTPException(401) from None
    except InvalidEvent:
        raise HTTPException(400) from None
    except IrrelevantEvent:
        raise HTTPException(422) from None
    except NotAccepted as exc:
        logger.warning("Aviso do Bling recusado: %s", exc.code)
        raise HTTPException(409) from None
    except SecretsUnavailable:
        raise HTTPException(503) from None
    return Response(status_code=204)
