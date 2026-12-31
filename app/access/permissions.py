"""Perfis e permissões. Só regras: nada aqui depende do banco, do HTTP ou do modelo de IA.

O padrão é negar: o que não está escrito nas tabelas abaixo não é permitido.
"""

import uuid
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from enum import StrEnum


class Role(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    MANAGER = "manager"
    SELLER = "seller"


class Permission(StrEnum):
    MANAGE_PEOPLE = "manage_people"
    MANAGE_UNITS = "manage_units"
    MANAGE_BLING = "manage_bling"
    MANAGE_RULES = "manage_rules"  # o que conta como venda; só o proprietário decide
    MANAGE_ASSISTANT = "manage_assistant"  # que modelos recebem as perguntas da equipe; só o proprietário
    VIEW_AUDIT = "view_audit"
    VIEW_ORDERS = "view_orders"
    VIEW_STOCK = "view_stock"
    VIEW_OPERATIONS = "view_operations"  # as vendas acompanhadas; o vendedor, só as próprias
    VIEW_REVENUE = "view_revenue"
    VIEW_COSTS = "view_costs"
    # Os módulos sensíveis do Bling. Por enquanto só o proprietário os tem: abrir para outro perfil é decisão dele.
    VIEW_PURCHASES = "view_purchases"
    VIEW_FINANCE = "view_finance"
    VIEW_FISCAL = "view_fiscal"
    VIEW_CUSTOMERS = "view_customers"
    VIEW_COMMISSIONS = "view_commissions"
    CURATE = "curate"
    USE_CHAT = "use_chat"
    RECEIVE_RECOMMENDATIONS = "receive_recommendations"
    VIEW_OFFER_RESULTS = "view_offer_results"  # o que a equipe fez com as sugestões e como as vendas terminaram


class Reach(StrEnum):
    COMPANY = "company"
    UNITS = "units"  # só as unidades em que a pessoa atua


_EVERYONE = {Permission.USE_CHAT: Reach.COMPANY, Permission.RECEIVE_RECOMMENDATIONS: Reach.COMPANY}

GRANTED: Mapping[Role, Mapping[Permission, Reach]] = {
    Role.OWNER: dict.fromkeys(Permission, Reach.COMPANY),
    Role.ADMIN: _EVERYONE
    | dict.fromkeys(
        (
            Permission.MANAGE_PEOPLE,
            Permission.MANAGE_BLING,
            Permission.VIEW_AUDIT,
            Permission.VIEW_ORDERS,
            Permission.VIEW_STOCK,
            Permission.VIEW_OPERATIONS,
            Permission.VIEW_REVENUE,
            Permission.VIEW_OFFER_RESULTS,
        ),
        Reach.COMPANY,
    ),
    Role.MANAGER: _EVERYONE
    | dict.fromkeys(
        (
            Permission.VIEW_ORDERS,
            Permission.VIEW_STOCK,
            Permission.VIEW_OPERATIONS,
            Permission.VIEW_REVENUE,
            Permission.VIEW_OFFER_RESULTS,
        ),
        Reach.UNITS,
    ),
    Role.SELLER: _EVERYONE
    | dict.fromkeys((Permission.VIEW_ORDERS, Permission.VIEW_STOCK, Permission.VIEW_OPERATIONS), Reach.UNITS),
}

# O que pode ser ligado para uma pessoa, além do perfil. O proprietário já tem tudo.
OPTIONAL: Mapping[Role, Mapping[Permission, Reach]] = {
    Role.OWNER: {},
    Role.ADMIN: {Permission.VIEW_COSTS: Reach.COMPANY, Permission.CURATE: Reach.COMPANY},
    Role.MANAGER: {Permission.VIEW_COSTS: Reach.UNITS, Permission.CURATE: Reach.COMPANY},
    Role.SELLER: {Permission.CURATE: Reach.COMPANY},
}

_MANAGED: Mapping[Role, frozenset[Role]] = {
    Role.OWNER: frozenset(Role),
    Role.ADMIN: frozenset({Role.MANAGER, Role.SELLER}),
    Role.MANAGER: frozenset(),
    Role.SELLER: frozenset(),
}


class AccessDenied(Exception):
    """Recusa que pode ser mostrada. Não diz se o recurso existe em outra empresa."""

    def __init__(self) -> None:
        super().__init__("Você não tem permissão para esta operação.")


@dataclass(frozen=True)
class Access:
    """O que uma pessoa pode fazer em uma empresa, lido do banco na transação em que é usado.

    Não guarde entre operações: o perfil pode mudar, e o vínculo, ser revogado.
    """

    user_id: uuid.UUID
    company_id: uuid.UUID
    role: Role
    units: frozenset[uuid.UUID] = frozenset()
    extras: frozenset[Permission] = frozenset()

    def reach(self, permission: Permission) -> Reach | None:
        """Até onde a permissão vale; None se não foi concedida."""
        if permission in GRANTED[self.role]:
            return GRANTED[self.role][permission]
        return OPTIONAL[self.role].get(permission) if permission in self.extras else None

    def allows(self, permission: Permission, unit_id: uuid.UUID | None = None) -> bool:
        """Sem unidade, a pergunta é sobre a empresa toda: quem só alcança unidades recebe não.

        Uma consulta ao Bling ainda não sabe a que unidade pertence, então fica fechada para gerentes
        e vendedores sem nenhuma regra especial.
        """
        reach = self.reach(permission)
        return reach is Reach.COMPANY or (reach is Reach.UNITS and unit_id in self.units)

    def reaches(self, units: Collection[uuid.UUID]) -> bool:
        """Se alcança todas estas unidades. A mesma regra de `actor_reaches_unit`, no banco."""
        return self.role in (Role.OWNER, Role.ADMIN) or set(units) <= self.units

    def units_for(self, permission: Permission) -> frozenset[uuid.UUID] | None:
        """As unidades que uma consulta pode alcançar; None é a empresa toda. Sem a permissão, recusa.

        O filtro entra na consulta, antes de ler, contar, somar ou paginar. Buscar tudo e esconder depois deixaria
        a quantidade, o total e o número de páginas contarem o que a pessoa não pode ver.
        """
        reach = self.reach(permission)
        if reach is None:
            raise AccessDenied()
        return None if reach is Reach.COMPANY else self.units

    def require(self, permission: Permission, unit_id: uuid.UUID | None = None) -> None:
        if not self.allows(permission, unit_id):
            raise AccessDenied()

    def manages(self, role: Role) -> bool:
        """Pode criar, alterar ou desativar o vínculo de alguém com este perfil?"""
        return role in _MANAGED[self.role]

    def may_grant(self, permission: Permission) -> bool:
        """Custos, só o proprietário concede. O resto, só quem gerencia pessoas e já tem a permissão."""
        if permission is Permission.VIEW_COSTS:
            return self.role is Role.OWNER
        return self.allows(Permission.MANAGE_PEOPLE) and self.allows(permission)
