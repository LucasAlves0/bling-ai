"""A matriz de permissões, sem banco. Repete docs/ACCESS.md por extenso, de propósito."""

import re
import unittest
import uuid
from pathlib import Path

from isolation import block_external_access

from app.access.actions import Action, Resource, require_known
from app.access.capabilities import capabilities
from app.access.permissions import GRANTED, OPTIONAL, Access, AccessDenied, Permission, Role

block_external_access()

MINE, OTHER = uuid.uuid4(), uuid.uuid4()
P = Permission
EVERYONE = {P.USE_CHAT, P.RECEIVE_RECOMMENDATIONS}
# perfil → (na empresa toda, só nas próprias unidades)
MATRIX = {
    Role.OWNER: (set(Permission), set()),
    Role.ADMIN: (
        EVERYONE
        | {
            P.MANAGE_PEOPLE,
            P.MANAGE_BLING,
            P.VIEW_AUDIT,
            P.VIEW_ORDERS,
            P.VIEW_STOCK,
            P.VIEW_REVENUE,
            P.VIEW_OPERATIONS,
            P.VIEW_OFFER_RESULTS,
        },
        set(),
    ),
    Role.MANAGER: (EVERYONE, {P.VIEW_ORDERS, P.VIEW_STOCK, P.VIEW_REVENUE, P.VIEW_OPERATIONS, P.VIEW_OFFER_RESULTS}),
    Role.SELLER: (EVERYONE, {P.VIEW_ORDERS, P.VIEW_STOCK, P.VIEW_OPERATIONS}),
}


def access(role: Role, *extras: Permission) -> Access:
    return Access(uuid.uuid4(), uuid.uuid4(), role, frozenset({MINE}), frozenset(extras))


class MatrixTests(unittest.TestCase):
    def test_every_role_and_permission(self):
        for role, (company, units) in MATRIX.items():
            person = access(role)
            for permission in Permission:
                with self.subTest(role=role, permission=permission):
                    self.assertEqual(person.allows(permission), permission in company)
                    self.assertEqual(person.allows(permission, MINE), permission in company | units)
                    self.assertEqual(person.allows(permission, OTHER), permission in company)

    def test_extra_permissions_start_disabled_and_respect_the_role(self):
        for role in (Role.ADMIN, Role.MANAGER, Role.SELLER):
            self.assertFalse(access(role).allows(P.CURATE))
            self.assertFalse(access(role).allows(P.VIEW_COSTS, MINE))
            self.assertTrue(access(role, P.CURATE).allows(P.CURATE))
        self.assertTrue(access(Role.ADMIN, P.VIEW_COSTS).allows(P.VIEW_COSTS))
        manager = access(Role.MANAGER, P.VIEW_COSTS)
        self.assertEqual([manager.allows(P.VIEW_COSTS, unit) for unit in (MINE, OTHER, None)], [True, False, False])
        # Mesmo que o dado chegue errado, um vendedor não vê custos nem ganha uma permissão que não é opcional.
        self.assertFalse(access(Role.SELLER, P.VIEW_COSTS).allows(P.VIEW_COSTS, MINE))
        self.assertFalse(access(Role.SELLER, P.MANAGE_PEOPLE).allows(P.MANAGE_PEOPLE))

    def test_reach_of_a_query(self):
        """O filtro de uma consulta: a empresa toda, algumas unidades, nenhuma ou uma recusa."""
        for role, (company, units) in MATRIX.items():
            person = access(role)
            for permission in Permission:
                with self.subTest(role=role, permission=permission):
                    if permission in company | units:
                        self.assertEqual(person.units_for(permission), None if permission in company else {MINE})
                    else:
                        self.assertRaises(AccessDenied, person.units_for, permission)
        nowhere = Access(uuid.uuid4(), uuid.uuid4(), Role.SELLER)
        self.assertEqual(nowhere.units_for(P.VIEW_STOCK), frozenset())

    def test_what_the_page_offers_follows_the_matrix(self):
        """Escrito por extenso: o Bling serve só à empresa ligada, e só a quem alcança a empresa toda."""
        local = {
            Role.OWNER: {
                "chat",
                "estoque",
                "operacoes",
                "sugestoes",
                "pessoas",
                "unidades",
                "auditoria",
                "regras",
                "assistente",
                "curadoria",
                "resultados",
                "compras",
                "financeiro",
                "fiscal",
                "clientes",
                "comissoes",
            },
            Role.ADMIN: {"chat", "estoque", "operacoes", "sugestoes", "resultados", "pessoas", "auditoria"},
            Role.MANAGER: {"chat", "estoque", "operacoes", "sugestoes", "resultados"},
            Role.SELLER: {"chat", "estoque", "operacoes", "sugestoes"},
        }
        bling = {"bling", "pedidos", "faturamento"}
        for role, expected in local.items():
            person = access(role)
            whole = bling if role in (Role.OWNER, Role.ADMIN) else set()
            self.assertEqual(set(capabilities(person)), expected | whole, role)

    def test_refusal_does_not_explain_what_exists(self):
        access(Role.SELLER).require(P.VIEW_ORDERS, MINE)
        messages = set()
        for permission, unit in ((P.VIEW_ORDERS, OTHER), (P.VIEW_ORDERS, None), (P.VIEW_AUDIT, None)):
            with self.assertRaises(AccessDenied) as caught:
                access(Role.SELLER).require(permission, unit)
            messages.add(str(caught.exception))
        self.assertEqual(len(messages), 1)

    def test_who_manages_and_who_grants(self):
        managed = {role: {other for other in Role if access(role).manages(other)} for role in Role}
        self.assertEqual(
            managed,
            {Role.OWNER: set(Role), Role.ADMIN: {Role.MANAGER, Role.SELLER}, Role.MANAGER: set(), Role.SELLER: set()},
        )
        self.assertTrue(access(Role.OWNER).may_grant(P.VIEW_COSTS))
        # Ter custos não autoriza a concedê-los.
        self.assertFalse(access(Role.ADMIN, P.VIEW_COSTS).may_grant(P.VIEW_COSTS))
        self.assertFalse(access(Role.ADMIN).may_grant(P.CURATE))
        self.assertTrue(access(Role.ADMIN, P.CURATE).may_grant(P.CURATE))
        self.assertFalse(access(Role.SELLER, P.CURATE).may_grant(P.CURATE))

    def test_administrator_sees_every_stock_but_does_not_manage_units(self):
        admin = access(Role.ADMIN)
        self.assertEqual([admin.allows(P.VIEW_STOCK, unit) for unit in (MINE, OTHER, None)], [True] * 3)
        self.assertFalse(admin.allows(P.MANAGE_UNITS, MINE))

    def test_every_role_is_described(self):
        self.assertEqual((set(GRANTED), set(OPTIONAL)), (set(Role), set(Role)))


class CatalogTests(unittest.TestCase):
    def test_every_action_belongs_to_a_known_resource(self):
        self.assertEqual({action.resource for action in Action}, set(Resource))
        for action in Action:
            self.assertRegex(action, r"^[a-z_]+\.[a-z_]+$")
            require_known(action)

    def test_the_page_names_every_action(self):
        page = (Path(__file__).parents[1] / "app/static/team-view.js").read_text(encoding="utf-8")
        named = re.search(r"export const ACTIONS = \{(.*?)\};", page, re.DOTALL)[1]
        self.assertEqual(set(re.findall(r'^  "([\w.]+)":', named, re.MULTILINE)), {action.value for action in Action})

    def test_text_is_not_an_action(self):
        for value in ("ana.silva", "unit.exploded", "unit.renamed", "", None):
            with self.subTest(value=value), self.assertRaisesRegex(TypeError, "^A ação precisa ser um membro"):
                require_known(value)


if __name__ == "__main__":
    unittest.main()
