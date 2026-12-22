"""Autenticidade e leitura dos webhooks de pedido de venda do Bling.

Contrato: https://developer.bling.com.br/webhooks. O payload traz vendedor, loja, situação e
total, mas não os itens nem a unidade de negócio.
"""

import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

SIGNATURE_HEADER = "X-Bling-Signature-256"
_SIGNATURE = re.compile(r"sha256=([0-9a-fA-F]{64})")
_ACTIONS = {"order.created": "created", "order.updated": "updated", "order.deleted": "deleted"}


class InvalidEvent(Exception):
    """A mensagem não segue o contrato. Nunca carrega o conteúdo recebido."""


class IrrelevantEvent(Exception):
    """Mensagem autêntica de outro recurso, como produto ou estoque."""


@dataclass(frozen=True)
class OrderEvent:
    event_id: str
    action: str  # created | updated | deleted
    company_id: str
    sent_at: datetime
    order_id: int
    seller_id: int | None = None
    store_id: int | None = None
    status_id: int | None = None
    total: Decimal | None = None
    # Vínculos que o evento declarou vazios. Um campo ausente é diferente: não anuncia nada.
    unlinked: frozenset[str] = frozenset()


def sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def signature_is_valid(body: bytes, header: str | None, secret: str) -> bool:
    """Confere o HMAC dos bytes recebidos, antes de qualquer leitura do JSON."""
    match = _SIGNATURE.fullmatch(header or "")
    if not match or not secret:
        return False
    return hmac.compare_digest(sign(body, secret), "sha256=" + match.group(1).lower())


def positive_int(value: Any) -> int | None:
    """O Bling usa 0 para "sem vínculo"; aqui isso é ausência."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def nested_id(source: Any, key: str) -> int | None:
    inner = source.get(key) if isinstance(source, dict) else None
    return positive_int(inner.get("id")) if isinstance(inner, dict) else None


def decimal_or_none(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        return None
    number = Decimal(value)
    return number if number.is_finite() else None


def loads(text: str | bytes) -> Any:
    """JSON com `Decimal` nos números quebrados, para comparar valores sem erro binário."""
    return json.loads(text, parse_float=Decimal)


def parse_company(body: bytes) -> tuple[dict[str, Any], str]:
    try:
        message = loads(body)
    except (ValueError, RecursionError):
        raise InvalidEvent() from None
    company = message.get("companyId") if isinstance(message, dict) else None
    if not isinstance(company, str) or not company:
        raise InvalidEvent()
    return message, company


def parse_event(message: dict[str, Any]) -> OrderEvent:
    name, event_id, data = message.get("event"), message.get("eventId"), message.get("data")
    if not isinstance(name, str) or not isinstance(event_id, str) or not 0 < len(event_id) <= 100:
        raise InvalidEvent()
    if name not in _ACTIONS:
        raise IrrelevantEvent()
    if message.get("version") != "v1" or not isinstance(data, dict):
        raise InvalidEvent()
    try:
        sent_at = datetime.fromisoformat(message.get("date"))
    except (TypeError, ValueError):
        raise InvalidEvent() from None
    order_id = positive_int(data.get("id"))
    if order_id is None or sent_at.tzinfo is None:
        raise InvalidEvent()
    return OrderEvent(
        event_id=event_id,
        action=_ACTIONS[name],
        company_id=message["companyId"],
        sent_at=sent_at,
        order_id=order_id,
        seller_id=nested_id(data, "vendedor"),
        store_id=nested_id(data, "loja"),
        status_id=nested_id(data, "situacao"),
        total=decimal_or_none(data.get("total")),
        unlinked=frozenset(key for key in ("vendedor", "loja") if data.get(key) == {"id": 0}),
    )
