"""Nomes fixos das conexões, sem depender de mais nada: o banco, a configuração e o resto da aplicação os usam."""

from enum import StrEnum


class Connector(StrEnum):
    """Cada conector tem a própria autorização. Uma nunca serve à outra."""

    BLING_MCP = "bling_mcp"
    BLING_REST = "bling_rest"  # aplicativo próprio e webhooks: previsto para a entrega 8, sem uso ainda


# Os conectores com um filtro de loja comprovado na consulta de pedidos. Nenhum: `listSalesOrders`, do MCP, não tem.
# Incluir um aqui só mostra a escolha na página. A consulta por unidade ainda precisa ser escrita em `CompanyUse.run`.
SEPARATES_UNITS: frozenset[Connector] = frozenset()


class FailureCode(StrEnum):
    """O que fica no banco sobre uma conexão ou consulta que falhou. A lista é a mesma do banco (migração 0025)."""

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
    # Desde a 6.4: o que o status HTTP e o catálogo permitem distinguir.
    LIMITED = "limited"
    UNAVAILABLE = "unavailable"
    FORBIDDEN = "forbidden"
    CONTRACT = "contract"
    TOOL = "tool"  # o Bling respondeu, e disse que não conseguiu
    RENEWAL_LOST = "renewal_lost"  # não se sabe se o código foi gasto, e ele não é usado de novo


class SecretsUnavailable(Exception):
    """Falta a chave, ou ela não abre este segredo. Quem resolve é quem opera o servidor."""

    def __init__(self) -> None:
        super().__init__("A conexão com o Bling está indisponível neste servidor. Avise quem administra a instalação.")
