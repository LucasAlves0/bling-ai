"""Cada empresa só enxerga e altera o que é dela, conferido pelo banco em cada comando.

Revisão: 0005
Anterior: 0004

A API informa, no início da transação, quem é a pessoa e em qual empresa ela está
(app/access/context.py). O banco não acredita: confere se o vínculo existe e continua ativo. Sem
contexto, ou com um vínculo revogado, nenhuma linha aparece.

A dona das tabelas, usada só pelas migrações e por comandos locais, não é filtrada.
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

_API, _BACKUP = "bling_ai_api", "bling_ai_backup"
_TABLES = "companies", "users", "units", "company_memberships", "unit_memberships", "audit_events"

# Depois de uma transação com contexto, a variável fica vazia na conexão, e não ausente: daí o nullif.
_USER = "nullif(current_setting('app.user_id', true), '')::uuid"
_COMPANY = "nullif(current_setting('app.company_id', true), '')::uuid"
_MEMBER = f"""
    FROM public.company_memberships m
    JOIN public.users u ON u.id = m.user_id
    JOIN public.companies c ON c.id = m.company_id
    WHERE m.company_id = {_COMPANY} AND m.user_id = {_USER}
      AND m.deactivated_at IS NULL AND u.deactivated_at IS NULL AND c.deactivated_at IS NULL
"""

# SECURITY DEFINER: leem o vínculo sem passar pelo filtro que elas mesmas alimentam. Só respondem
# sobre o contexto atual, e o search_path vazio impede trocar uma tabela por outra.
_FUNCTIONS = {
    "actor_company": ("uuid", f"SELECT m.company_id {_MEMBER}"),
    "actor_role": ("text", f"SELECT m.role::text {_MEMBER}"),
    # A pessoa que entrou e ainda não escolheu a empresa. Vazio se já houver uma empresa no contexto.
    "person_choosing": (
        "uuid",
        f"SELECT u.id FROM public.users u WHERE u.id = {_USER} "  # noqa: S608 (só constantes daqui)
        f"AND u.deactivated_at IS NULL AND {_COMPANY} IS NULL",
    ),
}

# Entre parênteses com SELECT, cada função roda uma vez por comando, e não uma vez por linha.
_IN_COMPANY = "company_id = (SELECT actor_company())"
_OWNER = "(SELECT actor_role()) = 'owner'"
_MANAGES = f"({_OWNER} OR ((SELECT actor_role()) = 'admin' AND {{role}}::text IN ('manager', 'seller')))"
_MANAGES_MEMBER = f"""{_IN_COMPANY} AND EXISTS (
    SELECT FROM company_memberships m WHERE m.company_id = unit_memberships.company_id
    AND m.user_id = unit_memberships.user_id AND {_MANAGES.format(role="m.role")})"""
_MANAGES_ROW = f"{_IN_COMPANY} AND {_MANAGES.format(role='role')}"

# (tabela, política, comando, o que enxerga, o que pode gravar)
_POLICIES = (
    ("companies", "current_company", "SELECT", "id = (SELECT actor_company())", None),
    (
        "companies",
        "own_companies",
        "SELECT",
        "deactivated_at IS NULL AND EXISTS (SELECT FROM company_memberships m WHERE m.company_id = companies.id "
        "AND m.user_id = (SELECT person_choosing()) AND m.deactivated_at IS NULL)",
        None,
    ),
    # A pessoa é global; aqui ela só aparece para quem está em uma empresa da qual ela participa.
    (
        "users",
        "same_company",
        "SELECT",
        "EXISTS (SELECT FROM company_memberships m WHERE m.user_id = users.id "
        "AND m.company_id = (SELECT actor_company()))",
        None,
    ),
    ("users", "oneself", "SELECT", "id = (SELECT person_choosing())", None),
    ("units", "current_company", "SELECT", _IN_COMPANY, None),
    ("units", "owner_creates", "INSERT", None, f"{_IN_COMPANY} AND {_OWNER}"),
    ("units", "owner_changes", "UPDATE", f"{_IN_COMPANY} AND {_OWNER}", f"{_IN_COMPANY} AND {_OWNER}"),
    ("company_memberships", "current_company", "SELECT", _IN_COMPANY, None),
    ("company_memberships", "own_links", "SELECT", "user_id = (SELECT person_choosing())", None),
    ("company_memberships", "manager_creates", "INSERT", None, _MANAGES_ROW),
    ("company_memberships", "manager_changes", "UPDATE", _MANAGES_ROW, _MANAGES_ROW),
    ("unit_memberships", "current_company", "SELECT", _IN_COMPANY, None),
    ("unit_memberships", "manager_creates", "INSERT", None, _MANAGES_MEMBER),
    ("unit_memberships", "manager_changes", "UPDATE", _MANAGES_MEMBER, _MANAGES_MEMBER),
    (
        "audit_events",
        "administrators_read",
        "SELECT",
        f"{_IN_COMPANY} AND (SELECT actor_role()) IN ('owner', 'admin')",
        None,
    ),
    # Ninguém registra uma ação em nome de outra pessoa.
    ("audit_events", "members_record", "INSERT", None, f"{_IN_COMPANY} AND actor_id = {_USER}"),
)

# Uma política compara a linha antiga ou a nova, nunca as duas; ligar uma permissão é a diferença.
_GUARD_EXTRAS = f"""
CREATE FUNCTION guard_extra_permissions() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
    actor text := public.actor_role();
BEGIN
    -- Sem pessoa no contexto, é um comando local da dona das tabelas; a API já é barrada pelas políticas.
    IF actor IS NULL OR actor = 'owner' THEN
        RETURN NEW;
    END IF;
    IF NEW.can_view_costs AND NOT coalesce(OLD.can_view_costs, false) THEN
        RAISE EXCEPTION 'Só o proprietário concede acesso a custos e margens.'
            USING ERRCODE = 'insufficient_privilege', CONSTRAINT = 'only_owner_grants_costs';
    END IF;
    IF NEW.can_curate AND NOT coalesce(OLD.can_curate, false) AND NOT EXISTS (
        SELECT FROM public.company_memberships m
        WHERE m.company_id = public.actor_company() AND m.user_id = {_USER} AND m.can_curate
    ) THEN
        RAISE EXCEPTION 'Só quem tem a permissão pode concedê-la.'
            USING ERRCODE = 'insufficient_privilege', CONSTRAINT = 'only_curators_grant_curation';
    END IF;
    RETURN NEW;
END $$
"""

# O que a API perde em relação à 0003: criar empresas e pessoas (serão os convites e a ativação do
# proprietário, na 4.1) e alterar chaves, que mudariam um registro de empresa.
_COLUMNS = {
    "units": "name, updated_at, deactivated_at",
    "company_memberships": "role, can_view_costs, can_curate, updated_at, deactivated_at",
    "unit_memberships": "updated_at, deactivated_at",
}
_AUDIT_COLUMNS = "company_id, unit_id, actor_id, action, resource_type, resource_id, outcome, correlation_id"
_WRITTEN = "companies, users, units, company_memberships, unit_memberships"


def upgrade() -> None:
    ignores = "SELECT count(*) FROM pg_roles WHERE rolname = :backup AND rolbypassrls"
    if op.get_bind().scalar(sa.text(ignores), {"backup": _BACKUP}) != 1:
        # Sem isto, os backups passariam a falhar, porque o pg_dump recusa uma leitura filtrada.
        raise RuntimeError("O papel de backup precisa ser atualizado. Execute antes: python -m ops.provision")
    for name, (kind, body) in _FUNCTIONS.items():
        op.execute(
            f"CREATE FUNCTION {name}() RETURNS {kind} LANGUAGE sql STABLE SECURITY DEFINER "
            f"SET search_path = '' AS $$ {body} $$"
        )
    op.execute(_GUARD_EXTRAS)
    op.execute(
        "CREATE TRIGGER guard_extra_permissions BEFORE INSERT OR UPDATE ON company_memberships "
        "FOR EACH ROW EXECUTE FUNCTION guard_extra_permissions()"
    )
    functions = ", ".join(f"{name}()" for name in _FUNCTIONS)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {functions}, guard_extra_permissions() FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {functions} TO {_API}")

    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    for table, name, action, using, check in _POLICIES:
        clauses = (f" USING ({using})" if using else "") + (f" WITH CHECK ({check})" if check else "")
        op.execute(f"CREATE POLICY {name} ON {table} FOR {action} TO {_API}{clauses}")

    op.execute(f"REVOKE UPDATE ON {_WRITTEN} FROM {_API}")
    op.execute(f"REVOKE INSERT ON companies, users FROM {_API}")
    for table, columns in _COLUMNS.items():
        op.execute(f"GRANT UPDATE ({columns}) ON {table} TO {_API}")
    op.execute(f"GRANT SELECT, INSERT ({_AUDIT_COLUMNS}) ON audit_events TO {_API}")


def downgrade() -> None:
    op.execute(f"REVOKE ALL ON audit_events FROM {_API}")
    for table, columns in _COLUMNS.items():
        op.execute(f"REVOKE UPDATE ({columns}) ON {table} FROM {_API}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {_WRITTEN} TO {_API}")
    for table, name, *_ in _POLICIES:
        op.execute(f"DROP POLICY {name} ON {table}")
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    op.execute("DROP TRIGGER guard_extra_permissions ON company_memberships")
    op.execute(f"DROP FUNCTION guard_extra_permissions(), {', '.join(f'{name}()' for name in _FUNCTIONS)}")
