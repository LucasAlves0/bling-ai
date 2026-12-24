"""O acesso de uma sessão, lido de uma vez: perfil, permissões adicionais e unidades.

Revisão: 0018
Anterior: 0017

Substitui `session_is_owner`, que só sabia responder sobre proprietários. A função informa; quem decide o que o
perfil permite continua sendo app/access/permissions.py.
"""

from alembic import context, op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

_LIMITS = "integer, integer"

# Tudo nulo se a sessão não estiver pronta nesta empresa. Uma unidade desativada não conta.
_SESSION_ACCESS = """
CREATE FUNCTION session_access(p_session uuid, p_user uuid, p_company uuid, p_idle integer, p_seller_idle integer,
                               OUT role text, OUT can_view_costs boolean, OUT can_curate boolean, OUT units uuid[])
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
BEGIN
    SELECT * INTO known FROM public.sessions s
        WHERE s.id = p_session AND s.user_id = p_user AND s.company_id = p_company;
    IF public.session_step(known, p_idle, p_seller_idle) IS DISTINCT FROM 'ready' THEN
        RETURN;
    END IF;
    SELECT m.role, m.can_view_costs, m.can_curate, ARRAY(
            SELECT l.unit_id FROM public.unit_memberships l JOIN public.units n ON n.id = l.unit_id
            WHERE l.company_id = p_company AND l.user_id = p_user
              AND l.deactivated_at IS NULL AND n.deactivated_at IS NULL)
        INTO role, can_view_costs, can_curate, units
        FROM public.company_memberships m
        WHERE m.company_id = p_company AND m.user_id = p_user AND m.deactivated_at IS NULL;
END $$
"""


def _replace(old: str, new: str, definition: str) -> None:
    op.execute(f"DROP FUNCTION {old}")
    op.execute(definition)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {new} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {new} TO bling_ai_api")


_OLD, _NEW = f"session_is_owner(uuid, uuid, uuid, {_LIMITS})", f"session_access(uuid, uuid, uuid, {_LIMITS})"


def upgrade() -> None:
    _replace(_OLD, _NEW, _SESSION_ACCESS)


def downgrade() -> None:
    _replace(_NEW, _OLD, context.script.get_revision("0013").module._IS_OWNER)
