"""Senhas, convites e tentativas de senha, com isolamento desde a criação.

Revisão: 0007
Anterior: 0006

A API não tem nenhuma permissão em `user_credentials` e `password_attempts`, e não lê o hash do link
de um convite. O aceite passa só pelas funções da 0008.
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_ROLES = "'owner', 'admin', 'manager', 'seller'"
_OLD_ACTIONS = "'unit.created', 'unit.renamed', 'unit.deactivated'"
_NEW_ACTIONS = (
    "'company.created', "
    "'activation.issued', 'activation.reissued', 'activation.cancelled', 'activation.accepted', "
    "'invitation.issued', 'invitation.reissued', 'invitation.cancelled', 'invitation.accepted', "
    "'membership.created', 'membership.reactivated', 'membership.changed', 'account.activated'"
)

# As mesmas expressões da 0005: uma migração não importa outra, que não pode mudar.
_USER = "nullif(current_setting('app.user_id', true), '')::uuid"
_IN_COMPANY = "company_id = (SELECT actor_company())"
_MANAGES = (
    "((SELECT actor_role()) = 'owner' OR ((SELECT actor_role()) = 'admin' AND role::text IN ('manager', 'seller')))"
)
_POLICIES = (
    # Cada um vê e cancela os convites dos perfis que gerencia. Gerentes e vendedores não veem nenhum.
    ("invitations", "manager_reads", "SELECT", f"{_IN_COMPANY} AND {_MANAGES}", None),
    ("invitations", "manager_issues", "INSERT", None, f"{_IN_COMPANY} AND {_MANAGES} AND invited_by = {_USER}"),
    # Um convite encerrado não muda mais, e só as funções da 0008 o marcam como aceito.
    (
        "invitations",
        "manager_closes",
        "UPDATE",
        f"{_IN_COMPANY} AND {_MANAGES} AND status = 'pending'",
        f"{_IN_COMPANY} AND {_MANAGES} AND status::text IN ('cancelled', 'replaced', 'expired')",
    ),
    (
        "invitation_units",
        "manager_reads",
        "SELECT",
        f"{_IN_COMPANY} AND EXISTS (SELECT FROM invitations i WHERE i.id = invitation_id)",
        None,
    ),
    (
        "invitation_units",
        "manager_issues",
        "INSERT",
        None,
        f"{_IN_COMPANY} AND EXISTS (SELECT FROM invitations i WHERE i.id = invitation_id "  # noqa: S608
        f"AND i.status = 'pending' AND i.invited_by = {_USER}) "
        "AND EXISTS (SELECT FROM units u WHERE u.id = unit_id AND u.deactivated_at IS NULL)",
    ),
)
_READABLE = "id, company_id, email, role, invited_by, replaces_id, status, created_at, expires_at, closed_at"
_ISSUED = "id, company_id, email, role, invited_by, replaces_id, token_hash, expires_at"


def _replace_actions(actions: str) -> None:
    op.drop_constraint(op.f("ck_audit_events_action_known"), "audit_events", type_="check")
    op.create_check_constraint(op.f("ck_audit_events_action_known"), "audit_events", f"action::text IN ({actions})")


def upgrade() -> None:
    now = sa.text("now()")
    op.create_table(
        "user_credentials",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.CheckConstraint("password_hash ~ '^[$]argon2id[$]'", name=op.f("ck_user_credentials_argon2id_only")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_user_credentials_users"), ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_user_credentials")),
    )
    op.create_table(
        "invitations",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("invited_by", sa.Uuid(), nullable=True),
        sa.Column("replaces_id", sa.Uuid(), nullable=True),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        sa.Column("status", sa.String(length=16), server_default=sa.text("'pending'"), nullable=False),
        sa.Column("failed_attempts", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("accepted_by", sa.Uuid(), nullable=True),
        sa.CheckConstraint(
            "email = lower(btrim(email)) AND position('@' in email) > 1", name=op.f("ck_invitations_email_normalized")
        ),
        sa.CheckConstraint(f"role::text IN ({_ROLES})", name=op.f("ck_invitations_role_known")),
        sa.CheckConstraint(
            "status::text IN ('pending', 'accepted', 'cancelled', 'replaced', 'expired', 'locked')",
            name=op.f("ck_invitations_status_known"),
        ),
        sa.CheckConstraint("octet_length(token_hash) = 32", name=op.f("ck_invitations_token_is_hashed")),
        sa.CheckConstraint(
            "expires_at > created_at AND expires_at <= created_at + interval '31 days'",
            name=op.f("ck_invitations_expires_soon"),
        ),
        sa.CheckConstraint(
            "(status = 'pending') = (closed_at IS NULL)", name=op.f("ck_invitations_closed_when_decided")
        ),
        sa.CheckConstraint(
            "(status = 'accepted') = (accepted_by IS NOT NULL)", name=op.f("ck_invitations_accepted_by_someone")
        ),
        sa.CheckConstraint(
            "invited_by IS NOT NULL OR role = 'owner'", name=op.f("ck_invitations_activation_is_for_owner")
        ),
        sa.ForeignKeyConstraint(
            ["company_id"], ["companies.id"], name=op.f("fk_invitations_companies"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "invited_by"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name="fk_invitations_invited_by",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "accepted_by"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name="fk_invitations_accepted_by",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "replaces_id"],
            ["invitations.company_id", "invitations.id"],
            name="fk_invitations_replaces",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invitations")),
        sa.UniqueConstraint("company_id", "id", name=op.f("uq_invitations_company_id_id")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_invitations_token_hash")),
    )
    pending = sa.text("status = 'pending'")
    op.create_index(
        "uq_invitations_one_pending", "invitations", ["company_id", "email"], unique=True, postgresql_where=pending
    )
    op.create_index(
        "uq_invitations_one_activation",
        "invitations",
        ["company_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending' AND invited_by IS NULL"),
    )
    op.create_table(
        "invitation_units",
        sa.Column("invitation_id", sa.Uuid(), nullable=False),
        sa.Column("unit_id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["company_id", "invitation_id"],
            ["invitations.company_id", "invitations.id"],
            name=op.f("fk_invitation_units_invitations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "unit_id"],
            ["units.company_id", "units.id"],
            name=op.f("fk_invitation_units_units"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("invitation_id", "unit_id", name=op.f("pk_invitation_units")),
    )
    op.create_table(
        "password_attempts",
        sa.Column("purpose", sa.String(length=16), nullable=False),
        sa.Column("email_hash", sa.LargeBinary(), nullable=False),
        sa.Column("failures", sa.Integer(), nullable=False),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("blocked_until", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "purpose::text IN ('invitation', 'sign_in')", name=op.f("ck_password_attempts_purpose_known")
        ),
        sa.PrimaryKeyConstraint("purpose", "email_hash", name=op.f("pk_password_attempts")),
    )

    for table in ("user_credentials", "invitations", "invitation_units", "password_attempts"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    for table, name, action, using, check in _POLICIES:
        clauses = (f" USING ({using})" if using else "") + (f" WITH CHECK ({check})" if check else "")
        op.execute(f"CREATE POLICY {name} ON {table} FOR {action} TO {_API}{clauses}")
    op.execute(f"GRANT SELECT ({_READABLE}), INSERT ({_ISSUED}), UPDATE (status, closed_at) ON invitations TO {_API}")
    op.execute(f"GRANT SELECT, INSERT ON invitation_units TO {_API}")
    _replace_actions(f"{_OLD_ACTIONS}, {_NEW_ACTIONS}")


def downgrade() -> None:
    op.execute(
        "LOCK TABLE user_credentials, invitations, invitation_units, password_attempts, audit_events "
        "IN ACCESS EXCLUSIVE MODE"
    )
    used = f"""SELECT EXISTS (SELECT FROM user_credentials) OR EXISTS (SELECT FROM invitations)
                   OR EXISTS (SELECT FROM audit_events WHERE action::text IN ({_NEW_ACTIONS}))"""  # noqa: S608
    if op.get_bind().scalar(sa.text(used)):
        raise RuntimeError("Há senhas, convites ou registros deles: a reversão os apagaria. Veja docs/DATABASE.md.")
    _replace_actions(_OLD_ACTIONS)
    for table in ("password_attempts", "invitation_units", "invitations", "user_credentials"):
        op.drop_table(table)
