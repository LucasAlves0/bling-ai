"""O que uma pessoa pode usar agora, com a frase que explica cada recusa.

Só regras. A matriz está em permissions.py; aqui ninguém ganha nada que ela não dê. Se a empresa já está ligada ao
Bling é outra pergunta: quem a administra precisa poder conectá-la pela primeira vez.
"""

from app.access.permissions import Access, Permission, Reach

NOT_ALLOWED = "Seu perfil não permite esta operação."
# O Bling não diz a que unidade um pedido pertence. Mostrar os da empresa toda e esconder depois não protegeria.
NO_UNITS_YET = "Seu perfil consulta só as suas unidades, e os pedidos do Bling ainda não estão separados por unidade."
# Igual para qualquer unidade, da empresa ou não: a recusa não diz quais existem.
UNIT_NOT_SEPARATED = "Os pedidos do Bling ainda não estão separados por unidade. Consulte a empresa toda."

# As operações que usam a conexão da empresa com o Bling.
_BLING = frozenset(
    {
        Permission.MANAGE_BLING, Permission.VIEW_ORDERS, Permission.VIEW_REVENUE, Permission.VIEW_PURCHASES,
        Permission.VIEW_FINANCE, Permission.VIEW_FISCAL, Permission.VIEW_CUSTOMERS, Permission.VIEW_COMMISSIONS,
    }
)  # fmt: skip
_NAMES = {
    Permission.MANAGE_BLING: "bling",
    Permission.VIEW_ORDERS: "pedidos",
    Permission.VIEW_REVENUE: "faturamento",
    Permission.VIEW_STOCK: "estoque",
    Permission.VIEW_OPERATIONS: "operacoes",
    Permission.USE_CHAT: "chat",
    Permission.MANAGE_RULES: "regras",
    Permission.MANAGE_ASSISTANT: "assistente",
    Permission.CURATE: "curadoria",
    Permission.RECEIVE_RECOMMENDATIONS: "sugestoes",
    Permission.VIEW_OFFER_RESULTS: "resultados",
    Permission.MANAGE_PEOPLE: "pessoas",
    Permission.MANAGE_UNITS: "unidades",
    Permission.VIEW_AUDIT: "auditoria",
    Permission.VIEW_PURCHASES: "compras",
    Permission.VIEW_FINANCE: "financeiro",
    Permission.VIEW_FISCAL: "fiscal",
    Permission.VIEW_CUSTOMERS: "clientes",
    Permission.VIEW_COMMISSIONS: "comissoes",
}


def refusal(access: Access, permission: Permission) -> str | None:
    """Por que a pessoa não pode fazer isto agora; None se puder."""
    reach = access.reach(permission)
    if permission in _BLING and reach is Reach.UNITS:
        return NO_UNITS_YET
    return None if reach else NOT_ALLOWED


def capabilities(access: Access) -> list[str]:
    """Para a página escolher o que desenhar. Esconder um botão não protege nada: cada rota confere de novo."""
    return [name for permission, name in _NAMES.items() if refusal(access, permission) is None]
