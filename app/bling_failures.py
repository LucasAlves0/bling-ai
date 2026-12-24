"""Falhas ao falar com o Bling, em dois textos fixos: um para o log e outro para a pessoa.

O texto das exceções do SDK pode conter corpo de resposta, state ou URLs. Aqui ficam só a etapa e uma mensagem
escolhida pelo tipo do erro; números de status HTTP são os únicos valores extraídos.
"""

import math
import re
from dataclasses import dataclass

import httpx2
from mcp.client.auth import OAuthFlowError, OAuthRegistrationError, OAuthTokenError
from mcp.shared.exceptions import MCPError
from mcp_types import REQUEST_TIMEOUT

from app.access.permissions import AccessDenied
from app.integrations.catalog import ContractChanged
from app.integrations.codes import FailureCode, SecretsUnavailable
from app.integrations.resilience import BlingForbidden, BlingLimited, BlingUnavailable, leaves
from app.mcp_auth import (
    AuthorizationDenied,
    AuthorizationInProgress,
    AuthorizationRequired,
    AuthorizationTimeout,
    ConnectionChanged,
    ConnectionNotAllowed,
    ConnectionNotConfirmed,
    InvalidAuthorizationUrl,
    OtherAccount,
    ScopeNotAccepted,
)


class RenewalFailed(Exception):
    """O Bling não respondeu ao pedido de renovação de um jeito que permita concluir algo."""

    def __init__(self, status: int | None = None) -> None:
        self.status = status
        super().__init__("A renovação do acesso não teve resposta utilizável.")


class RevocationFailed(Exception):
    """O Bling não confirmou que desligou o acesso."""


_HTTP_STATUS = re.compile(r"^(?:Token exchange failed \(|Token refresh failed: |Registration failed: )(\d{3})")


@dataclass
class Failure:
    stage: str
    message: str  # para o log e para quem investiga: pode citar o protocolo e códigos
    plain: str = ""
    kind: FailureCode | None = None  # quando a etapa sozinha não diz o que houve

    @property
    def code(self) -> FailureCode:
        return self.kind or FailureCode(self.stage)

    @property
    def shown(self) -> str:
        """O que a pessoa lê na página."""
        return self.plain or _PLAIN.get(self.stage) or self.message


# Na etapa "authorization" e em "timeout", a mensagem já serve para a pessoa, salvo onde houver `plain`.
_PLAIN = {
    "client_registration": "O Bling não aceitou iniciar a conexão. Tente conectar de novo.",
    "token_exchange": "O Bling não liberou o acesso. Tente conectar de novo.",
    "scope": "O Bling não ofereceu um acesso só de leitura. Quem cuida do sistema precisa decidir como continuar.",
    "renewal": "Não foi possível renovar o acesso ao Bling agora. Tente de novo em instantes.",
    "issuer": "Não foi possível confirmar que a resposta veio do Bling. Por segurança, a conexão foi interrompida.",
    "discovery": "Não foi possível começar a conexão com o Bling. Tente de novo em instantes.",
    "mcp_session": "O Bling não conseguiu responder agora. Tente de novo em instantes.",
    "network": "Não foi possível falar com o Bling. Tente de novo em instantes.",
    "unexpected": "Algo deu errado ao falar com o Bling. Tente de novo em instantes.",
    "limited": "O Bling recebeu consultas demais agora. Tente de novo em instantes.",
    "unavailable": "O Bling não conseguiu responder agora. Tente de novo em instantes.",
    "forbidden": "O Bling não permitiu esta consulta com o acesso atual. Quem administra pode conectar de novo.",
    "contract": "O Bling mudou esta consulta, e ela fica parada até o Teseu ser ajustado. Avise quem cuida do sistema.",
    "tool": "O Bling não conseguiu executar a consulta.",
}
# Erros nossos cuja frase já serve para a pessoa.
_EXPLAINED = {
    AuthorizationRequired: FailureCode.REQUIRED,
    AuthorizationInProgress: FailureCode.IN_PROGRESS,
    AuthorizationTimeout: FailureCode.EXPIRED,
    ConnectionChanged: FailureCode.CHANGED,
    ConnectionNotAllowed: FailureCode.NOT_ALLOWED,
    ConnectionNotConfirmed: FailureCode.NOT_CONFIRMED,
    OtherAccount: FailureCode.OTHER_ACCOUNT,
}
_TIMED_OUT = "O Bling não respondeu dentro do tempo limite."
_NOT_COMPLETED = "A autorização no Bling não foi concluída. Tente conectar de novo."


_RECALLED = {
    **{code: str(kind()) for kind, code in _EXPLAINED.items()},
    **dict.fromkeys((FailureCode.DENIED, FailureCode.INVALID_URL, FailureCode.FLOW), _NOT_COMPLETED),
    FailureCode.INTERRUPTED: "A conexão foi interrompida antes do fim. Conecte de novo.",
}


def recall_failure(code: str) -> Failure:
    """A falha de uma tentativa conduzida por outro processo, ou antes de reiniciar, a partir do que foi guardado."""
    kind = FailureCode(code)
    if kind in _RECALLED:
        return Failure("authorization", _RECALLED[kind], kind=kind)
    return Failure(kind, {"timeout": _TIMED_OUT, "storage": str(SecretsUnavailable())}.get(kind, _PLAIN.get(kind, "")))


def _http_status_suffix(exc: BaseException) -> str:
    match = _HTTP_STATUS.match(str(exc))
    return f" (HTTP {match.group(1)})" if match else ""


def _wait_message(seconds: float | None) -> str:
    if not seconds or seconds < 1:
        return ""
    return f"O Bling recebeu consultas demais agora. Tente de novo em {math.ceil(seconds)} segundos."


def describe_failure(exc: BaseException) -> Failure:
    found = leaves(exc)
    # Prefere o erro mais específico quando o grupo tiver vários.
    leaf = next((e for e in found if isinstance(e, (OAuthFlowError, MCPError))), found[0])
    if isinstance(leaf, AccessDenied):  # o vínculo acabou enquanto o Bling respondia
        leaf = ConnectionNotAllowed()
    text = str(leaf)

    if isinstance(leaf, AuthorizationDenied):
        if leaf.code == "invalid_scope":
            return Failure("scope", "O Bling recusou as permissões pedidas (invalid_scope).")
        return Failure(
            "authorization", f"Autorização recusada pelo provedor ({leaf.code}).", _NOT_COMPLETED, FailureCode.DENIED
        )
    if type(leaf) in _EXPLAINED:
        return Failure("authorization", str(leaf), kind=_EXPLAINED[type(leaf)])
    if isinstance(leaf, SecretsUnavailable):
        return Failure("storage", str(leaf))
    if isinstance(leaf, ScopeNotAccepted):
        return Failure("scope", str(leaf))
    if isinstance(leaf, InvalidAuthorizationUrl):
        return Failure("authorization", str(leaf), _NOT_COMPLETED, FailureCode.INVALID_URL)
    if isinstance(leaf, BlingLimited):
        return Failure("limited", str(leaf), _wait_message(leaf.seconds))
    if isinstance(leaf, BlingUnavailable):
        return Failure("unavailable", f"{leaf} (HTTP {leaf.status}).")
    if isinstance(leaf, BlingForbidden):
        return Failure("forbidden", "O Bling recusou a consulta com um acesso válido (HTTP 403).")
    if isinstance(leaf, ContractChanged):
        return Failure("contract", str(leaf))
    if isinstance(leaf, RenewalFailed):
        return Failure("renewal", f"{leaf} (HTTP {leaf.status})." if leaf.status else str(leaf))
    if isinstance(leaf, OAuthRegistrationError):
        return Failure("client_registration", "Falha no registro dinâmico do cliente" + _http_status_suffix(leaf) + ".")
    if isinstance(leaf, OAuthTokenError):
        if text.startswith("Token exchange failed"):
            return Failure("token_exchange", "Falha na troca do código por token" + _http_status_suffix(leaf) + ".")
        return Failure("token_exchange", "Resposta de token inválida ou não utilizável.")
    if isinstance(leaf, OAuthFlowError):
        if text.startswith("Authorization response iss mismatch"):
            return Failure("issuer", "O iss do retorno não corresponde ao emissor publicado pelo servidor.")
        if text.startswith("Authorization response missing iss"):
            return Failure("issuer", "O retorno não trouxe o iss que o servidor de autorização anuncia.")
        if text.startswith("Authorization server metadata issuer mismatch"):
            return Failure("issuer", "O emissor dos metadados não corresponde ao servidor de autorização esperado.")
        if text.startswith("State parameter mismatch"):
            return Failure(
                "authorization",
                "O state recebido não corresponde ao gerado pelo SDK.",
                _NOT_COMPLETED,
                FailureCode.FLOW,
            )
        if text.startswith("Protected resource"):
            return Failure("discovery", "Falha na descoberta dos metadados do recurso protegido.")
        return Failure("authorization", "Falha no fluxo OAuth.", _NOT_COMPLETED, FailureCode.FLOW)
    if isinstance(leaf, httpx2.TimeoutException | TimeoutError) or (
        isinstance(leaf, MCPError) and leaf.code == REQUEST_TIMEOUT
    ):
        return Failure("timeout", _TIMED_OUT)
    if isinstance(leaf, MCPError):
        return Failure("mcp_session", f"O servidor MCP retornou erro (código {leaf.code}).")
    if isinstance(leaf, httpx2.HTTPError):
        return Failure("network", f"Falha de comunicação HTTP ({type(leaf).__name__}).")
    return Failure("unexpected", f"Erro inesperado ({type(leaf).__name__}).")
