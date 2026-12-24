"""O teto do segundo fator passa a valer em todos os caminhos, e trocar a senha cancela uma troca de e-mail pendente.

Revisão: 0020
Anterior: 0019

Até a 0019, quem não tinha códigos de emergência não era parado: o teto suspendia a senha, mas uma sessão já na etapa
do código e o link de recuperação continuavam aceitando tentativas, e o aceite de um convite só contava. Aqui, cem
recusas seguidas suspendem o aplicativo sempre. Para não trancar quem não tem códigos, a nonagésima fecha só o caminho
em uso, e as dez últimas ficam para o outro. Desenho em docs/ACCOUNT_SECURITY.md.

Um aplicativo que já passou de cem recusas sob a regra anterior não é suspenso aqui: a próxima recusa o suspende.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_NOTICE = "'reset_locked'"
_ACTION = "'password.reset_suspended'"
_LIMIT = 100
# As dez últimas tentativas são do caminho que ainda não foi atacado.
_RESERVED = 90

# --- regras, sem acesso para a API --------------------------------------------------------------

# Nunca os dois caminhos fechados ao mesmo tempo: suspender a senha reabre o link. As recusas não são esquecidas.
_REOPEN_LINK = (
    "    PERFORM public.record_account_event(p_user, 'password.suspended', 'succeeded', NULL, p_correlation);\n",
    "    UPDATE public.totp_factors f SET reset_suspended_at = NULL\n"
    "        WHERE f.user_id = p_user AND f.reset_suspended_at IS NOT NULL;\n"
    "    PERFORM public.record_account_event(p_user, 'password.suspended', 'succeeded', NULL, p_correlation);\n",
)

_LIMIT_FACTOR = f"""
CREATE FUNCTION limit_factor(p_user uuid, p_path text, p_correlation uuid, OUT limit_reached boolean, OUT message uuid)
LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
    known public.totp_factors;
BEGIN
    SELECT * INTO known FROM public.totp_factors f WHERE f.user_id = p_user AND f.activated_at IS NOT NULL;
    limit_reached := coalesce(known.consecutive_refusals >= {_LIMIT}, false);
    IF limit_reached THEN
        UPDATE public.totp_factors f SET suspended_at = clock_timestamp()
            WHERE f.id = known.id AND f.suspended_at IS NULL;
        IF FOUND THEN
            PERFORM public.record_account_event(p_user, 'factor.suspended', 'succeeded', NULL, p_correlation);
            message := public.queue_notice(p_user, 'factor_locked');
        END IF;
        RETURN;
    ELSIF known.id IS NULL OR known.consecutive_refusals < {_RESERVED} OR known.reset_suspended_at IS NOT NULL
        OR EXISTS (SELECT FROM public.recovery_codes r WHERE r.user_id = p_user AND r.used_at IS NULL)
        OR EXISTS (SELECT FROM public.user_credentials c WHERE c.user_id = p_user AND c.suspended_at IS NOT NULL) THEN
        RETURN;
    END IF;
    limit_reached := true;
    IF p_path = 'password' THEN
        message := public.suspend_password(p_user, p_correlation);
    ELSE
        -- Quem errou aqui lê o e-mail, mas não mostrou saber a senha: ela continua valendo para o titular.
        UPDATE public.totp_factors f SET reset_suspended_at = clock_timestamp() WHERE f.id = known.id;
        PERFORM public.record_account_event(p_user, 'password.reset_suspended', 'succeeded', NULL, p_correlation);
        message := public.queue_notice(p_user, 'reset_locked');
    END IF;
END $$
"""  # noqa: S608 (só constantes daqui)

# --- funções da API -----------------------------------------------------------------------------

# Olha o estado, e não o motivo: a mesma transação já gravou as recusas, com a pessoa travada.
_ACCEPT = f"""
CREATE FUNCTION accept_invitation(p_token bytea, p_name text, p_new_hash text, p_verified_hash text,
                                  p_correlation uuid, p_factor uuid, p_counter bigint,
                                  OUT outcome text, OUT messages uuid[])
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    person uuid;
    extra uuid;
BEGIN
    messages := '{{}}';
    outcome := public.finish_acceptance(p_token, p_name, p_new_hash, p_verified_hash, p_correlation, p_factor,
                                        p_counter);
    IF outcome NOT IN ('refused', 'factor_refused', 'cancelled') THEN
        RETURN;
    END IF;
    SELECT u.id INTO person FROM public.users u JOIN public.invitations i ON i.email = u.email
        WHERE i.id = public.invitation_of_code(p_token);
    IF EXISTS (SELECT FROM public.user_credentials c
               WHERE c.user_id = person AND c.consecutive_refusals >= {_LIMIT}) THEN
        messages := messages || public.suspend_password(person, p_correlation);
    END IF;
    SELECT l.message INTO extra FROM public.limit_factor(person, 'password', p_correlation) AS l;
    messages := array_remove(messages || extra, NULL);
END $$
"""  # noqa: S608 (só constantes daqui)

_FINISH_ACCEPTANCE = "finish_acceptance(bytea, text, text, text, uuid, uuid, bigint)"
_ACCEPT_SIGNATURE = "accept_invitation(bytea, text, text, text, uuid, uuid, bigint)"
_OLD_LIMIT = "limit_factor(uuid, uuid)"
_NEW_LIMIT = "limit_factor(uuid, text, uuid)"


def _previous(number: str):
    return context.script.get_revision(number).module


def _replaced() -> list[tuple[str, tuple[tuple[str, str], ...]]]:
    """As funções da 0016 como estão hoje, cada uma com os trechos que mudam."""
    recovery = _previous("0016")
    *_, acceptance, use, step = recovery._replaced()
    factor_check = recovery._swapped()[-1][1]
    reopened = "consecutive_refusals = 0"
    ended = (
        "EXISTS (SELECT FROM public.user_credentials c\n"
        "                      WHERE c.user_id = p_session.user_id AND c.suspended_at IS NOT NULL)"
    )
    return [
        (recovery._SUSPEND, (_REOPEN_LINK,)),
        (
            recovery._STORE,
            # O pedido pode ser de quem sabia a senha antiga. Convites não entram: são da empresa, não da pessoa.
            (("e.kind = 'reset' AND e.closed_at", "e.kind::text IN ('reset', 'change_email') AND e.closed_at"),),
        ),
        (
            recovery._BEGIN,
            (
                (
                    "    ELSIF p_typed IS NULL THEN\n",
                    "    ELSIF known.reset_suspended_at IS NOT NULL THEN\n"
                    "        state := 'reset_suspended';\n"
                    "    ELSIF p_typed IS NULL THEN\n",
                ),
            ),
        ),
        (
            recovery._FINISH,
            (
                # Dentro da trava: um código certo que chegue junto com a recusa que fechou o caminho não passa.
                (
                    "        outcome := public.use_factor(owner.id, p_factor, p_counter, p_recovery);\n",
                    "        IF EXISTS (SELECT FROM public.totp_factors f\n"
                    "                   WHERE f.user_id = owner.id AND f.reset_suspended_at IS NOT NULL) THEN\n"
                    "            outcome := 'reset_suspended';\n"
                    "            PERFORM public.release_attempt('second_factor', owner.email, p_started_at);\n"
                    "            RETURN;\n"
                    "        END IF;\n"
                    "        outcome := public.use_factor(owner.id, p_factor, p_counter, p_recovery);\n",
                ),
                ("limit_factor(owner.id, p_correlation)", "limit_factor(owner.id, 'link', p_correlation)"),
            ),
        ),
        (
            factor_check,
            (("limit_factor(owner.id, p_correlation)", "limit_factor(owner.id, 'password', p_correlation)"),),
        ),
        (
            acceptance,
            (
                (
                    "        -- Conta para o teto da conta. A suspensão acontece na próxima recusa ao entrar.\n",
                    "        -- Conta para o teto da conta, que accept_invitation aplica nesta mesma transação.\n",
                ),
                (
                    "        IF refusal IN ('factor_required', 'reused') THEN\n",
                    "        -- Nenhuma delas é um erro de quem digitou: não gastam o convite.\n"
                    "        IF refusal IN ('factor_required', 'reused', 'suspended') THEN\n",
                ),
                (
                    "WHEN 'reused' THEN 'factor_reused' ELSE",
                    "WHEN 'reused' THEN 'factor_reused' WHEN 'suspended' THEN 'factor_suspended' ELSE",
                ),
            ),
        ),
        (
            use,
            (
                (
                    f"last_counter = p_counter, {reopened}",
                    f"last_counter = p_counter, {reopened},\n"
                    "                                       reset_suspended_at = NULL",
                ),
                (f"SET {reopened} WHERE", f"SET {reopened}, reset_suspended_at = NULL WHERE"),
            ),
        ),
        (
            step,
            (
                # Entrou com uma senha que depois foi suspensa e ainda não provou mais nada: recomeça. Quem já
                # tinha terminado de entrar continua.
                (
                    "        IF p_session.factor_confirmed_at IS NULL THEN\n            RETURN 'second_factor';\n",
                    "        IF p_session.factor_confirmed_at IS NULL THEN\n"
                    f"            RETURN CASE WHEN {ended}\n"
                    "                   THEN 'ended' ELSE 'second_factor' END;\n",
                ),
                (
                    "p_session.company_id) THEN\n        RETURN 'enrollment';\n",
                    "p_session.company_id) THEN\n"
                    f"        RETURN CASE WHEN {ended}\n"
                    "               THEN 'ended' ELSE 'enrollment' END;\n",
                ),
            ),
        ),
    ]


def _allow(kinds: str, actions: str) -> None:
    check = _previous("0016")._check
    check("ck_outgoing_emails_kind_known", "outgoing_emails", f"kind::text IN ({kinds})")
    check("ck_account_events_action_known", "account_events", f"action::text IN ({actions})")


def _known() -> tuple[str, str]:
    management = _previous("0019")
    kinds, actions, _ = management._known()
    return f"{kinds}, 'change_email', 'email_changed'", f"{actions}, {management._ACTIONS}"


def _swap_limit(old: str, statement: str, new: str) -> None:
    op.execute(f"DROP FUNCTION {old}")
    op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {new} FROM PUBLIC")


def upgrade() -> None:
    recovery = _previous("0016")
    op.execute("LOCK TABLE users, sessions, password_attempts, outgoing_emails IN ACCESS EXCLUSIVE MODE")
    op.add_column("totp_factors", sa.Column("reset_suspended_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        op.f("ck_totp_factors_only_active_reset_suspended"),
        "totp_factors",
        "reset_suspended_at IS NULL OR activated_at IS NOT NULL",
    )
    kinds, actions = _known()
    _allow(f"{kinds}, {_NOTICE}", f"{actions}, {_ACTION}")
    _swap_limit(_OLD_LIMIT, _LIMIT_FACTOR, _NEW_LIMIT)
    for statement, changes in _replaced():
        op.execute(recovery._again(recovery._changed(statement, *changes)))
    op.execute(_ACCEPT)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {_ACCEPT_SIGNATURE} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_ACCEPT_SIGNATURE} TO {_API}")
    # Só pela função que aplica o teto.
    op.execute(f"REVOKE EXECUTE ON FUNCTION {_FINISH_ACCEPTANCE} FROM {_API}")


def downgrade() -> None:
    closed = "SELECT EXISTS (SELECT FROM totp_factors WHERE reset_suspended_at IS NOT NULL)"
    if op.get_bind().scalar(sa.text(closed)):
        raise RuntimeError("Há recuperações por link suspensas, que esta volta reabriria. Restaure um backup anterior.")
    recovery = _previous("0016")
    op.execute("LOCK TABLE users, sessions, password_attempts, outgoing_emails IN ACCESS EXCLUSIVE MODE")
    op.execute(f"DROP FUNCTION {_ACCEPT_SIGNATURE}")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_FINISH_ACCEPTANCE} TO {_API}")
    for statement, _ in _replaced():
        op.execute(recovery._again(statement))
    _swap_limit(_NEW_LIMIT, recovery._LIMIT_FACTOR, _OLD_LIMIT)
    op.execute(f"DELETE FROM outgoing_emails WHERE kind = {_NOTICE}")  # noqa: S608 (só constantes daqui)
    op.execute("ALTER TABLE account_events DISABLE TRIGGER append_only")
    op.execute(f"DELETE FROM account_events WHERE action = {_ACTION}")  # noqa: S608 (só constantes daqui)
    op.execute("ALTER TABLE account_events ENABLE TRIGGER append_only")
    _allow(*_known())
    op.drop_constraint(op.f("ck_totp_factors_only_active_reset_suspended"), "totp_factors", type_="check")
    op.drop_column("totp_factors", "reset_suspended_at")
