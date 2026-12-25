"""Avisos de venda fictícios, assinados como os do Bling."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from app.pos.events import SIGNATURE_HEADER, sign

SECRET = "segredo-ficticio-do-aplicativo"  # noqa: S105 (valor de teste)
ACCOUNT = "conta-ficticia-1"


def message(
    order: int = 501, event_id: str = "ev-1", name: str = "order.updated", *, ago: float = 0, **changes: Any
) -> dict[str, Any]:
    """`changes` troca campos do pedido; `None` os retira."""
    data = {"id": order, "vendedor": {"id": 7}, "loja": {"id": 101}, "situacao": {"id": 6}, "total": 150.5}
    data |= {key: value for key, value in changes.items() if value is not None}
    for key in [key for key, value in changes.items() if value is None]:
        data.pop(key, None)
    return {
        "event": name,
        "eventId": event_id,
        "companyId": ACCOUNT,
        "version": "v1",
        "date": (datetime.now(UTC) - timedelta(seconds=ago)).isoformat(),
        "data": data,
    }


def signed(content: dict[str, Any] | bytes, secret: str = SECRET) -> dict[str, Any]:
    """O que passar a `http.post`."""
    body = content if isinstance(content, bytes) else json.dumps(content).encode()
    return {"content": body, "headers": {"content-type": "application/json", SIGNATURE_HEADER: sign(body, secret)}}
