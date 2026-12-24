"""Nomes fixos das conexões, sem depender de mais nada: o banco, a configuração e o resto da aplicação os usam."""

from enum import StrEnum


class Connector(StrEnum):
    """Cada conector tem a própria autorização. Uma nunca serve à outra."""

    BLING_MCP = "bling_mcp"
    BLING_REST = "bling_rest"  # aplicativo próprio e webhooks: previsto para a entrega 8, sem uso ainda


class FailureCode(StrEnum):
    """O que fica no banco sobre uma tentativa que falhou. A lista é a mesma da migração 0022."""

    DENIED = "denied"
    EXPIRED = "expired"
    NOT_ALLOWED = "not_allowed"
    NOT_CONFIRMED = "not_confirmed"
    INTERRUPTED = "interrupted"
    INVALID_URL = "invalid_url"
    FLOW = "flow"
    OTHER_ACCOUNT = "other_account"
    CHANGED = "changed"
    REQUIRED = "required"
    IN_PROGRESS = "in_progress"
    SCOPE = "scope"
    ISSUER = "issuer"
    REGISTRATION = "client_registration"
    TOKEN_EXCHANGE = "token_exchange"  # noqa: S105 (não é um acesso)
    DISCOVERY = "discovery"
    RENEWAL = "renewal"
    TIMEOUT = "timeout"
    NETWORK = "network"
    MCP_SESSION = "mcp_session"
    STORAGE = "storage"
    UNEXPECTED = "unexpected"


class SecretsUnavailable(Exception):
    """Falta a chave, ou ela não abre este segredo. Quem resolve é quem opera o servidor."""

    def __init__(self) -> None:
        super().__init__("A conexão com o Bling está indisponível neste servidor. Avise quem administra a instalação.")
