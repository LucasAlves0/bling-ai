"""A trilha administrativa aceita só ações de um catálogo fechado.

Revisão: 0006
Anterior: 0005

Antes, qualquer texto no formato `palavra.palavra` era aceito, inclusive o nome de uma pessoa. A lista
é a de app/access/actions.py, escrita por extenso porque uma migração não pode mudar com o código.

Se a trilha já tiver uma ação fora da lista, a migração para sem alterar nada: ela não pode ser
corrigida nem apagada em silêncio.
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

_TABLE = "audit_events"
_OLD = {
    "action_format": "action ~ '^[a-z_]+([.][a-z_]+)+$'",
    "resource_type_format": "resource_type ~ '^[a-z_]+$'",
}
_NEW = {
    "action_known": "action::text IN ('unit.created', 'unit.renamed', 'unit.deactivated')",
    "resource_type_matches": "resource_type::text = split_part(action::text, '.', 1)",
}


def _replace(old: dict[str, str], new: dict[str, str]) -> None:
    for name in old:
        op.drop_constraint(op.f(f"ck_{_TABLE}_{name}"), _TABLE, type_="check")
    for name, rule in new.items():
        op.create_check_constraint(op.f(f"ck_{_TABLE}_{name}"), _TABLE, rule)


def upgrade() -> None:
    _replace(_OLD, _NEW)


def downgrade() -> None:
    _replace(_NEW, _OLD)
