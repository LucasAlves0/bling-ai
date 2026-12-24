"""O nome, as preferências e o apelido da sessão, que cada pessoa muda na própria conta.

Revisão: 0021
Anterior: 0020

As preferências têm uma tabela própria, sem acesso direto da API: em `users`, quem administra a empresa as leria junto
com o nome. O apelido fica na sessão e termina com ela, porque a aplicação não guarda nada que identifique um
computador. As funções recebem o código da sessão, nunca o identificador de uma pessoa. Desenho em docs/PROFILE.md.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_ACTION = "'profile.name_changed'"
_LIMITS = "p_idle integer, p_seller_idle integer"

# 'conflict': o nome mudou depois de a pessoa abrir a tela. Quem decide o que fazer é ela, vendo o atual.
_CHANGE_NAME = f"""
CREATE FUNCTION change_own_name(p_token bytea, p_name text, p_previous text, {_LIMITS}, p_correlation uuid,
                                OUT step text, OUT outcome text, OUT name text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
BEGIN
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    SELECT u.name INTO name FROM public.users u WHERE u.id = known.user_id FOR NO KEY UPDATE;
    -- De novo, depois de esperar: outra mudança pode ter encerrado esta sessão.
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    step := public.session_step(known, p_idle, p_seller_idle);
    IF step <> 'ready' THEN
        step := CASE step WHEN 'idle' THEN 'expired' ELSE step END;
        name := NULL;
        RETURN;
    ELSIF name = p_name THEN
        outcome := 'same';
        RETURN;
    ELSIF name <> p_previous THEN
        outcome := 'conflict';
        RETURN;
    END IF;
    UPDATE public.users u SET name = p_name, updated_at = now() WHERE u.id = known.user_id;
    PERFORM public.record_account_event(known.user_id, 'profile.name_changed', 'succeeded', known.id, p_correlation);
    name := p_name;
    outcome := 'changed';
END $$
"""  # noqa: S608 (só constantes daqui)

# Sem linha para quem nunca mudou nada: os valores iniciais são os da aplicação.
_READ_PREFERENCES = f"""
CREATE FUNCTION own_preferences(p_token bytea, {_LIMITS}, OUT theme text, OUT enter_sends boolean)
RETURNS SETOF record LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT p.theme::text, p.enter_sends
    FROM public.sessions s JOIN public.user_preferences p ON p.user_id = s.user_id
    WHERE s.token_hash = p_token AND public.session_step(s, p_idle, p_seller_idle) IN ('company', 'ready')
$$
"""  # noqa: S608 (só constantes daqui)

# Só o que foi enviado muda: dois aparelhos que mexem em preferências diferentes não desfazem um o que o outro fez.
_SAVE_PREFERENCES = f"""
CREATE FUNCTION save_preferences(p_token bytea, p_theme text, p_enter_sends boolean, {_LIMITS},
                                 OUT step text, OUT theme text, OUT enter_sends boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
BEGIN
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    PERFORM FROM public.users u WHERE u.id = known.user_id FOR SHARE;
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    step := public.session_step(known, p_idle, p_seller_idle);
    IF step <> 'ready' THEN
        step := CASE step WHEN 'idle' THEN 'expired' ELSE step END;
        RETURN;
    END IF;
    INSERT INTO public.user_preferences AS p (user_id, theme, enter_sends)
        VALUES (known.user_id, coalesce(p_theme, 'light'), coalesce(p_enter_sends, true))
        ON CONFLICT (user_id) DO UPDATE SET theme = coalesce(p_theme, p.theme),
            enter_sends = coalesce(p_enter_sends, p.enter_sends), updated_at = now()
        RETURNING p.theme::text, p.enter_sends INTO save_preferences.theme, save_preferences.enter_sends;
END $$
"""  # noqa: S608 (só constantes daqui)

# Só a sessão que pede. Dar nome a outra exigiria saber em que computador ela está, e a aplicação não sabe.
_NAME_SESSION = f"""
CREATE FUNCTION label_session(p_token bytea, p_label text, {_LIMITS}, OUT step text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
BEGIN
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    PERFORM FROM public.users u WHERE u.id = known.user_id FOR SHARE;
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token FOR UPDATE;
    step := public.session_step(known, p_idle, p_seller_idle);
    IF step = 'ready' THEN
        UPDATE public.sessions s SET label = p_label WHERE s.id = known.id;
    END IF;
    step := CASE step WHEN 'idle' THEN 'expired' ELSE step END;
END $$
"""  # noqa: S608 (só constantes daqui)

_FOR_API = {
    "change_own_name(bytea, text, text, integer, integer, uuid)": _CHANGE_NAME,
    "own_preferences(bytea, integer, integer)": _READ_PREFERENCES,
    "save_preferences(bytea, text, boolean, integer, integer)": _SAVE_PREFERENCES,
    "label_session(bytea, text, integer, integer)": _NAME_SESSION,
}
_OWN_SESSIONS = "own_sessions(bytea, integer, integer)"


def _previous(number: str):
    return context.script.get_revision(number).module


def _allow(actions: str) -> None:
    _previous("0016")._check("ck_account_events_action_known", "account_events", f"action::text IN ({actions})")


def _known() -> str:
    limits = _previous("0020")
    return f"{limits._known()[1]}, {limits._ACTION}"


def _list_sessions(statement: str) -> None:
    """A resposta ganha ou perde uma coluna, e isso o PostgreSQL só aceita com a função refeita."""
    op.execute(f"DROP FUNCTION {_OWN_SESSIONS}")
    op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {_OWN_SESSIONS} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_OWN_SESSIONS} TO {_API}")


def _listed_before() -> str:
    return _previous("0019")._OWN_SESSIONS


def upgrade() -> None:
    op.execute("LOCK TABLE users, sessions IN ACCESS EXCLUSIVE MODE")
    op.create_table(
        "user_preferences",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("theme", sa.String(length=10), server_default="light", nullable=False),
        sa.Column("enter_sends", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("theme::text IN ('light', 'dark', 'auto')", name=op.f("ck_user_preferences_theme_known")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_user_preferences_users"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_user_preferences")),
    )
    op.add_column("sessions", sa.Column("label", sa.String(length=40), nullable=True))
    op.create_check_constraint(
        op.f("ck_sessions_label_filled"), "sessions", "btrim(label) <> '' AND btrim(label) = label"
    )
    _allow(f"{_known()}, {_ACTION}")
    _list_sessions(
        _previous("0016")._changed(
            _listed_before(),
            ("this_one boolean)", "this_one boolean, label text)"),
            ("s.id = me.id\n    FROM", "s.id = me.id, s.label::text\n    FROM"),
        )
    )
    for statement in _FOR_API.values():
        op.execute(statement)
    # Sem regras: nenhuma linha aparece para quem não é a dona, mesmo que um dia receba a permissão.
    op.execute("ALTER TABLE user_preferences ENABLE ROW LEVEL SECURITY")
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join(_FOR_API)} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FOR_API)} TO {_API}")


def downgrade() -> None:
    # Os nomes trocados continuam. As preferências e os apelidos se perdem: a pessoa escolhe de novo.
    op.execute("LOCK TABLE users, sessions IN ACCESS EXCLUSIVE MODE")
    op.execute(f"DROP FUNCTION {', '.join(_FOR_API)}")
    _list_sessions(_listed_before())
    op.execute("ALTER TABLE account_events DISABLE TRIGGER append_only")
    op.execute(f"DELETE FROM account_events WHERE action = {_ACTION}")  # noqa: S608 (só constantes daqui)
    op.execute("ALTER TABLE account_events ENABLE TRIGGER append_only")
    _allow(_known())
    op.drop_constraint(op.f("ck_sessions_label_filled"), "sessions", type_="check")
    op.drop_column("sessions", "label")
    op.drop_table("user_preferences")
