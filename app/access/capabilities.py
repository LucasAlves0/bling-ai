"""O que uma pessoa pode usar agora, juntando a matriz de permissões e a conexão deste servidor com o Bling.

Só regras. A matriz está em permissions.py; aqui ninguém ganha nada que ela não dê.
"""

import uuid

from app.access.permissions import Access, Permission, Reach

NOT_CONNECTED = "Esta empresa ainda não está ligada ao Bling neste servidor."
NOT_ALLOWED = "Seu perfil não permite esta operação."
# O Bling não diz a que unidade um pedido pertence. Mostrar os da empresa toda e esconder depois não protegeria.
NO_UNITS_YET = "Seu perfil consulta só as suas unidades, e os pedidos do Bling ainda não estão separados por unidade."

# As operações que usam a conexão da empresa com o Bling. Uma instalação atende uma empresa só, até a entrega 6.
_BLING = frozenset({Permission.MANAGE_BLING, Permission.VIEW_ORDERS, Permission.VIEW_REVENUE})
_NAMES = {
    Permission.MANAGE_BLING: "bling",
    Permission.VIEW_ORDERS: "pedidos",
    Permission.VIEW_REVENUE: "faturamento",
    Permission.USE_CHAT: "chat",
    Permission.MANAGE_PEOPLE: "pessoas",
    Permission.MANAGE_UNITS: "unidades",
    Permission.VIEW_AUDIT: "auditoria",
}


def refusal(access: Access, permission: Permission, connected: uuid.UUID | None) -> str | None:
    """Por que a pessoa não pode fazer isto agora; None se puder. `connected`: a empresa ligada a este servidor."""
    reach = access.reach(permission)
    if permission in _BLING:
        if connected is None or access.company_id != connected:
            return NOT_CONNECTED
        if reach is Reach.UNITS:
            return NO_UNITS_YET
    return None if reach else NOT_ALLOWED


def capabilities(access: Access, connected: uuid.UUID | None) -> list[str]:
    """Para a página escolher o que desenhar. Esconder um botão não protege nada: cada rota confere de novo."""
    return [name for permission, name in _NAMES.items() if refusal(access, permission, connected) is None]
