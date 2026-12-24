"""A trilha passa a aceitar a restauração de um backup e a desativação de um acesso.

Revisão: 0017
Anterior: 0016

As duas ações são gravadas por `ops.quarantine release`, quando um banco restaurado é liberado.
"""

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

_OLD = (
    "'unit.created', 'unit.renamed', 'unit.deactivated', 'company.created', 'activation.issued', "
    "'activation.reissued', 'activation.cancelled', 'activation.accepted', 'invitation.issued', "
    "'invitation.reissued', 'invitation.cancelled', 'invitation.accepted', 'membership.created', "
    "'membership.reactivated', 'membership.changed', 'account.activated'"
)
_NEW = "'company.restored', 'membership.deactivated'"


def _allow(actions: str) -> None:
    op.drop_constraint(op.f("ck_audit_events_action_known"), "audit_events", type_="check")
    op.create_check_constraint(op.f("ck_audit_events_action_known"), "audit_events", f"action::text IN ({actions})")


def upgrade() -> None:
    _allow(f"{_OLD}, {_NEW}")


def downgrade() -> None:
    # A trilha não pode ser apagada: se ela já tem uma das ações, o próprio banco recusa a regra antiga.
    _allow(_OLD)
