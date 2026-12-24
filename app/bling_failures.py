"""Falhas ao falar com o Bling, em dois textos fixos: um para o log e outro para a pessoa.

O texto das exceções do SDK pode conter corpo de resposta, state ou URLs. Aqui ficam só a etapa e uma mensagem
escolhida pelo tipo do erro; números de status HTTP são os únicos valores extraídos.
"""

import re
from dataclasses import dataclass

import httpx2
from mcp.client.auth import OAuthFlowError, OAuthRegistrationError, OAuthTokenError
from mcp.shared.exceptions import MCPError
from mcp_types import REQUEST_TIMEOUT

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


_HTTP_STATUS = re.compile(r"^(?:Token exchange failed \(|Token refresh failed: |Registration failed: )(\d{3})")


@dataclass
class Failure:
    stage: str
    message: str  # para o log e para quem investiga: pode citar o protocolo e códigos
    plain: str = ""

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
}
# Erros nossos cuja frase já serve para a pessoa.
_EXPLAINED = (AuthorizationRequired, ConnectionChanged, ConnectionNotAllowed, ConnectionNotConfirmed, OtherAccount)
_NOT_COMPLETED = "A autorização no Bling não foi concluída. Tente conectar de novo."


def _leaf_exceptions(exc: BaseException) -> list[BaseException]:
    if isinstance(exc, BaseExceptionGroup):
        return [leaf for inner in exc.exceptions for leaf in _leaf_exceptions(inner)]
    return [exc]


def _http_status_suffix(exc: BaseException) -> str:
    match = _HTTP_STATUS.match(str(exc))
    return f" (HTTP {match.group(1)})" if match else ""


def describe_failure(exc: BaseException) -> Failure:
    leaves = _leaf_exceptions(exc)
    # Prefere o erro mais específico quando o grupo tiver vários.
    leaf = next((e for e in leaves if isinstance(e, (OAuthFlowError, MCPError))), leaves[0])
    text = str(leaf)

    if isinstance(leaf, AuthorizationDenied):
        if leaf.code == "invalid_scope":
            return Failure("scope", "O Bling recusou as permissões pedidas (invalid_scope).")
        return Failure("authorization", f"Autorização recusada pelo provedor ({leaf.code}).", _NOT_COMPLETED)
    if isinstance(leaf, AuthorizationTimeout):
        return Failure("authorization", "Tempo esgotado aguardando a autorização no navegador.")
    if isinstance(leaf, AuthorizationInProgress):
        return Failure("authorization", "Já existe uma autorização em andamento.")
    if isinstance(leaf, _EXPLAINED):
        return Failure("authorization", str(leaf))
    if isinstance(leaf, ScopeNotAccepted):
        return Failure("scope", str(leaf))
    if isinstance(leaf, InvalidAuthorizationUrl):
        return Failure("authorization", str(leaf), _NOT_COMPLETED)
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
            return Failure("authorization", "O state recebido não corresponde ao gerado pelo SDK.", _NOT_COMPLETED)
        if text.startswith("Protected resource"):
            return Failure("discovery", "Falha na descoberta dos metadados do recurso protegido.")
        return Failure("authorization", "Falha no fluxo OAuth.", _NOT_COMPLETED)
    if isinstance(leaf, httpx2.TimeoutException) or (isinstance(leaf, MCPError) and leaf.code == REQUEST_TIMEOUT):
        return Failure("timeout", "O Bling não respondeu dentro do tempo limite.")
    if isinstance(leaf, MCPError):
        return Failure("mcp_session", f"O servidor MCP retornou erro (código {leaf.code}).")
    if isinstance(leaf, httpx2.HTTPError):
        return Failure("network", f"Falha de comunicação HTTP ({type(leaf).__name__}).")
    return Failure("unexpected", f"Erro inesperado ({type(leaf).__name__}).")
