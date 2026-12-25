"""O aviso que o Bling envia quando um pedido de venda muda: autenticidade e leitura. Sem banco nem HTTP.

Contrato em https://developer.bling.com.br/webhooks, conferido em parte na prova da entrega 2. O aviso traz vendedor,
loja, situação e total, mas não os itens. Nada além do que está em `OrderEvent` sai daqui.
"""

import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

SIGNATURE_HEADER = "X-Bling-Signature-256"
_SIGNATURE = re.compile(r"sha256=([0-9a-fA-F]{64})")
_PLAIN = re.compile(r"[!-~]{1,100}")
NOBODY = "0"  # como o Bling diz "sem vendedor" ou "sem loja". Não informar é outra coisa: None


class EventKind(StrEnum):
    CREATED = "created"
    UPDATED = "updated"
    DELETED = "deleted"


_KINDS = {f"order.{kind.value}": kind for kind in EventKind}


class InvalidEvent(Exception):
    """A mensagem não segue o contrato. Nunca carrega o conteúdo recebido."""


class IrrelevantEvent(Exception):
    """Mensagem autêntica sobre outra coisa, como um produto."""


@dataclass(frozen=True)
class OrderEvent:
    """Os códigos são textos opacos, como nos vínculos."""

    event_id: str
    kind: EventKind
    account: str
    order: str
    occurred_at: datetime
    store: str | None = None
    seller: str | None = None
    status: str | None = None
    total: Decimal | None = None


def sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def well_signed(header: str | None) -> bool:
    """Só o formato: evita procurar o segredo para quem nem tentou assinar."""
    return _SIGNATURE.fullmatch(header or "") is not None


def signature_is_valid(body: bytes, header: str, secret: str) -> bool:
    """Confere os bytes recebidos, antes de qualquer leitura do conteúdo."""
    return bool(secret) and hmac.compare_digest(sign(body, secret), header.lower())


def read_code(source: Any, key: str) -> str | None:
    """O código de `{"vendedor": {"id": 7}}`. "0" se o Bling declarou que não há; None se não informou."""
    inner = source.get(key) if isinstance(source, dict) else None
    value = inner.get("id") if isinstance(inner, dict) else None
    return str(value) if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def read_amount(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
        return None
    number = Decimal(str(value))
    # O banco guarda até 14 dígitos antes da vírgula: um valor maior que isso não é de uma venda.
    return number if number.is_finite() and abs(number) < Decimal(10) ** 14 else None


def read_event(body: bytes) -> OrderEvent:
    """Chame só depois de `signature_is_valid`."""
    try:
        message = json.loads(body, parse_float=Decimal)
    except (ValueError, RecursionError):
        raise InvalidEvent() from None
    if not isinstance(message, dict):
        raise InvalidEvent()
    name, event_id, account = (message.get(key) for key in ("event", "eventId", "companyId"))
    if not all(isinstance(value, str) and _PLAIN.fullmatch(value) for value in (name, event_id, account)):
        raise InvalidEvent()
    if name not in _KINDS:
        raise IrrelevantEvent()
    data = message.get("data")
    if message.get("version") != "v1" or not isinstance(data, dict):
        raise InvalidEvent()
    try:
        occurred_at = datetime.fromisoformat(message.get("date"))
    except (TypeError, ValueError):
        raise InvalidEvent() from None
    order = read_code({"order": data}, "order")
    if order in (None, NOBODY) or occurred_at.tzinfo is None:
        raise InvalidEvent()
    return OrderEvent(
        event_id=event_id,
        kind=_KINDS[name],
        account=account,
        order=order,
        occurred_at=occurred_at,
        store=read_code(data, "loja"),
        seller=read_code(data, "vendedor"),
        status=read_code(data, "situacao"),
        total=read_amount(data.get("total")),
    )
