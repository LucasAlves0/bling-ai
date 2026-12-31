"""A leitura pela REST v3 do Bling, para o que o MCP não oferece. Só GET, só caminhos do contrato, só para o Bling.

Nenhuma empresa tem este acesso ainda: ele pede um aplicativo cadastrado no Bling, com os módulos escolhidos, e a
autorização de quem administra a conta. Por isso a aplicação não cria um `BlingRest`: quem o usa hoje são os testes.
"""

import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Protocol
from urllib.parse import quote

import httpx2

from app.access.context import Identity
from app.erp.coverage import operations
from app.integrations.resilience import Refused
from app.mcp_auth import AuthorizationRequired
from app.tool_response import ResourceNotFound, ToolCallFailed, UnexpectedToolResponse

BASE = "https://api.bling.com.br/Api/v3"
MOST_BYTES = 5_000_000
SECONDS = 30.0


class RestGateway(Protocol):
    async def get(self, who: Identity, path: str, arguments: Mapping[str, Any]) -> Any: ...


class BlingRest:
    def __init__(
        self, token: Callable[[Identity], Awaitable[str]], transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        self._token, self._transport = token, transport

    async def get(self, who: Identity, path: str, arguments: Mapping[str, Any]) -> Any:
        """`path` é o do contrato, com as chaves. Um valor nunca muda de caminho nem de servidor."""
        operation = operations().get(path)
        if operation is None or operation.left_out or not arguments.keys() <= operation.parameters.keys():
            raise ValueError("Operação não permitida.")
        placed = {name for name, kind in operation.parameters.items() if kind.startswith("/")}
        if any(str(arguments.get(name, "")).strip(".") == "" for name in placed):  # vazio, “.” ou “..”: outro caminho
            raise ValueError("Operação não permitida.")
        where = path.format(**{name: quote(str(arguments[name]), safe="") for name in placed})
        query = [
            (f"{name}[]" if isinstance(value, list) else name, str(one).lower() if isinstance(one, bool) else str(one))
            for name, value in arguments.items()
            if name not in placed
            for one in (value if isinstance(value, list) else [value])
        ]
        headers = {"Authorization": f"Bearer {await self._token(who)}", "Accept": "application/json"}
        async with (
            httpx2.AsyncClient(transport=self._transport, timeout=SECONDS, follow_redirects=False) as client,
            client.stream("GET", BASE + where, params=query, headers=headers) as response,
        ):
            if response.status_code != 200:
                raise _refused(response)
            body = bytearray()
            async for block in response.aiter_bytes():
                body += block
                if len(body) > MOST_BYTES:
                    raise UnexpectedToolResponse("resposta grande demais")
        try:
            return json.loads(body)
        except ValueError:
            raise UnexpectedToolResponse("resposta que não é JSON") from None


def _refused(response: httpx2.Response) -> Exception:
    """O corpo não é lido: ele pode repetir dados da conta."""
    if response.status_code == 401:
        return AuthorizationRequired()
    if response.status_code == 404:
        return ResourceNotFound()
    if 300 <= response.status_code < 400:
        return UnexpectedToolResponse("um redirecionamento")
    return Refused.read(response).error() or ToolCallFailed()
