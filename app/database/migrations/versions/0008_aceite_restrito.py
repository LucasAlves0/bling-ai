"""Um vínculo com a empresa só nasce, ou volta, pelo aceite de um convite.

Revisão: 0008
Anterior: 0007

A API perde o acesso para criar vínculos e deixa de alcançar os desativados. No lugar, pode chamar
as funções abaixo, que conferem tudo de novo e não aceitam nenhum identificador vindo de fora: só o
hash do link, que ninguém adivinha.

O PostgreSQL não calcula Argon2id. A aplicação confere a senha e devolve o hash que conferiu; se ele
não for mais o guardado, o aceite é recusado.
"""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_IN_COMPANY = "company_id = (SELECT actor_company())"
_MANAGES = (
    "((SELECT actor_role()) = 'owner' OR ((SELECT actor_role()) = 'admin' AND role::text IN ('manager', 'seller')))"
)

# --- funções internas, que nenhum papel da aplicação pode chamar --------------------------------

_RECORD = """
CREATE FUNCTION record_event(p_company uuid, p_action text, p_actor uuid, p_resource uuid, p_outcome text,
                             p_correlation uuid) RETURNS void LANGUAGE sql SET search_path = '' AS $$
    INSERT INTO public.audit_events
        (company_id, action, resource_type, actor_id, resource_id, outcome, correlation_id)
    VALUES (p_company, p_action, split_part(p_action, '.', 1), p_actor, p_resource, p_outcome, p_correlation)
$$
"""

# Conta a tentativa ANTES de a senha ser conferida: pedidos simultâneos não passam do limite.
# A partir da terceira, a espera dobra até 15 minutos. Nunca é permanente e some depois de 24 horas.
_RESERVE = """
CREATE FUNCTION reserve_attempt(p_purpose text, p_email text) RETURNS integer
LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
    subject bytea := sha256(convert_to(p_email, 'UTF8'));
    moment timestamptz := clock_timestamp();
    known public.password_attempts;
    total integer;
BEGIN
    DELETE FROM public.password_attempts a WHERE (a.purpose, a.email_hash) IN (
        SELECT o.purpose, o.email_hash FROM public.password_attempts o
        WHERE o.last_attempt_at < moment - interval '24 hours' LIMIT 100 FOR UPDATE SKIP LOCKED);
    INSERT INTO public.password_attempts (purpose, email_hash, failures, last_attempt_at)
        VALUES (p_purpose, subject, 0, moment) ON CONFLICT DO NOTHING;
    SELECT * INTO known FROM public.password_attempts a
        WHERE a.purpose = p_purpose AND a.email_hash = subject FOR UPDATE;
    moment := clock_timestamp();
    IF known.blocked_until > moment THEN
        RETURN ceil(extract(epoch FROM known.blocked_until - moment));
    END IF;
    total := known.failures + 1;
    UPDATE public.password_attempts a SET failures = total, last_attempt_at = moment,
        blocked_until = CASE WHEN total >= 3
            THEN moment + least(900, 15 * power(2, least(total, 12) - 3)) * interval '1 second' END
        WHERE a.purpose = p_purpose AND a.email_hash = subject;
    RETURN 0;
END $$
"""

_CLEAR = """
CREATE FUNCTION clear_attempts(p_purpose text, p_email text) RETURNS void LANGUAGE sql SET search_path = '' AS $$
    DELETE FROM public.password_attempts
    WHERE purpose = p_purpose AND email_hash = sha256(convert_to(p_email, 'UTF8'))
$$
"""

# 'withdrawn': o prazo não acabou, mas algo mudou desde a emissão e o convite não vale agora.
_STATE = """
CREATE FUNCTION invitation_state(p_id uuid) RETURNS text LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
    inv public.invitations;
    valid boolean;
BEGIN
    SELECT * INTO inv FROM public.invitations i WHERE i.id = p_id;
    IF inv.status = 'accepted' THEN
        RETURN 'used';
    ELSIF inv.status = 'expired' OR (inv.status = 'pending' AND inv.expires_at <= clock_timestamp()) THEN
        RETURN 'expired';
    ELSIF inv.status <> 'pending' THEN
        RETURN 'cancelled';
    END IF;
    valid := EXISTS (SELECT FROM public.companies c WHERE c.id = inv.company_id AND c.deactivated_at IS NULL);
    IF inv.invited_by IS NULL THEN
        -- Ativação inicial: só vale enquanto a empresa não tiver um proprietário ativo.
        valid := valid AND NOT EXISTS (
            SELECT FROM public.company_memberships m JOIN public.users u ON u.id = m.user_id
            WHERE m.company_id = inv.company_id AND m.role = 'owner'
              AND m.deactivated_at IS NULL AND u.deactivated_at IS NULL);
    ELSE
        -- A autoridade de quem convidou é a de agora, e não a do dia em que convidou.
        valid := valid AND EXISTS (
            SELECT FROM public.company_memberships m JOIN public.users u ON u.id = m.user_id
            WHERE m.company_id = inv.company_id AND m.user_id = inv.invited_by
              AND m.deactivated_at IS NULL AND u.deactivated_at IS NULL
              AND (m.role = 'owner' OR (m.role = 'admin' AND inv.role::text IN ('manager', 'seller'))));
    END IF;
    valid := valid AND NOT EXISTS (
        SELECT FROM public.invitation_units iu JOIN public.units u ON u.id = iu.unit_id
        WHERE iu.invitation_id = inv.id AND u.deactivated_at IS NOT NULL);
    valid := valid AND (inv.role::text IN ('owner', 'admin') OR EXISTS (
        SELECT FROM public.invitation_units iu WHERE iu.invitation_id = inv.id));
    RETURN CASE WHEN valid THEN 'pending' ELSE 'withdrawn' END;
END $$
"""

# Uma vez por convite: quem repete o pedido não enche a trilha.
_REFUSED = """
CREATE FUNCTION record_withdrawn(p_id uuid, p_correlation uuid) RETURNS void
LANGUAGE sql SET search_path = '' AS $$
    SELECT public.record_event(i.company_id, k.action, NULL, i.id, 'failed', p_correlation)
    FROM public.invitations i,
         LATERAL (SELECT CASE WHEN i.invited_by IS NULL THEN 'activation' ELSE 'invitation' END || '.accepted')
             AS k (action)
    WHERE i.id = p_id AND NOT EXISTS (
        SELECT FROM public.audit_events e WHERE e.company_id = i.company_id AND e.resource_id = i.id
        AND e.action = k.action AND e.outcome = 'failed')
$$
"""

# --- funções que a API pode chamar --------------------------------------------------------------

_VIEW = """
CREATE FUNCTION view_invitation(p_token bytea)
RETURNS TABLE (state text, company text, role text, units text[], email text, expires_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    inv public.invitations;
BEGIN
    SELECT * INTO inv FROM public.invitations i WHERE i.token_hash = p_token;
    state := CASE WHEN inv.id IS NULL THEN 'invalid' ELSE public.invitation_state(inv.id) END;
    -- Um link que não vale mais não conta de quem era.
    IF state = 'pending' THEN
        SELECT c.name INTO company FROM public.companies c WHERE c.id = inv.company_id;
        role := inv.role;
        units := ARRAY(SELECT u.name::text FROM public.invitation_units iu JOIN public.units u ON u.id = iu.unit_id
                       WHERE iu.invitation_id = inv.id ORDER BY lower(u.name));
        email := inv.email;
        expires_at := inv.expires_at;
    END IF;
    RETURN NEXT;
END $$
"""

_BEGIN = """
CREATE FUNCTION begin_acceptance(p_token bytea, p_correlation uuid)
RETURNS TABLE (state text, wait_seconds integer, password_hash text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    inv public.invitations;
BEGIN
    wait_seconds := 0;
    SELECT * INTO inv FROM public.invitations i WHERE i.token_hash = p_token FOR UPDATE;
    state := CASE WHEN inv.id IS NULL THEN 'invalid' ELSE public.invitation_state(inv.id) END;
    IF state = 'withdrawn' THEN
        PERFORM public.record_withdrawn(inv.id, p_correlation);
    ELSIF state = 'pending' AND inv.failed_attempts >= 5 THEN
        state := 'cancelled';  -- as cinco já foram usadas; a última ainda pode estar em conferência
    ELSIF state = 'pending' THEN
        wait_seconds := public.reserve_attempt('invitation', inv.email);
        IF wait_seconds > 0 THEN
            state := 'wait';
        ELSE
            state := 'ready';
            UPDATE public.invitations i SET failed_attempts = i.failed_attempts + 1 WHERE i.id = inv.id;
            SELECT c.password_hash INTO password_hash FROM public.user_credentials c
                JOIN public.users u ON u.id = c.user_id WHERE u.email = inv.email;
        END IF;
    END IF;
    RETURN NEXT;
END $$
"""

_FINISH = """
CREATE FUNCTION finish_acceptance(p_token bytea, p_name text, p_new_hash text, p_verified_hash text,
                                  p_correlation uuid)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    inv public.invitations;
    person public.users;
    link public.company_memberships;
    current_state text;
    stored text;
    issuer_role text;
    kind text;
    identified boolean;
BEGIN
    SELECT * INTO inv FROM public.invitations i WHERE i.token_hash = p_token;
    IF inv.id IS NULL THEN
        RETURN 'invalid';
    END IF;
    -- Sempre nesta ordem: pessoas, vínculos, empresa, convite, unidades. Um rebaixamento bloqueia o
    -- vínculo e depois a empresa; a mesma ordem evita que os dois se travem. Daqui em diante, nada do
    -- que é conferido pode mudar até o fim da transação.
    PERFORM FROM public.users u WHERE u.id = inv.invited_by OR u.email = inv.email ORDER BY u.id FOR SHARE;
    SELECT * INTO person FROM public.users u WHERE u.email = inv.email;
    PERFORM FROM public.company_memberships m
        WHERE m.company_id = inv.company_id AND m.user_id IN (inv.invited_by, person.id)
        ORDER BY m.user_id FOR NO KEY UPDATE;
    PERFORM FROM public.companies c WHERE c.id = inv.company_id FOR NO KEY UPDATE;
    SELECT * INTO inv FROM public.invitations i WHERE i.token_hash = p_token FOR UPDATE;
    PERFORM FROM public.units u WHERE u.id IN (
        SELECT iu.unit_id FROM public.invitation_units iu WHERE iu.invitation_id = inv.id) ORDER BY u.id FOR SHARE;

    current_state := public.invitation_state(inv.id);
    IF current_state = 'withdrawn' THEN
        PERFORM public.record_withdrawn(inv.id, p_correlation);
    END IF;
    IF current_state <> 'pending' THEN
        RETURN current_state;
    END IF;
    kind := CASE WHEN inv.invited_by IS NULL THEN 'activation' ELSE 'invitation' END;

    SELECT c.password_hash INTO stored FROM public.user_credentials c WHERE c.user_id = person.id;
    IF p_new_hash IS NOT NULL THEN
        -- Primeira senha: pessoa nova, ou cadastro antigo que só existe nesta empresa. Quem já tem
        -- senha, está bloqueado ou aparece em outra empresa não passa por aqui.
        identified := person.id IS NULL OR (
            stored IS NULL AND person.deactivated_at IS NULL AND NOT EXISTS (
                SELECT FROM public.company_memberships o
                WHERE o.user_id = person.id AND o.company_id <> inv.company_id));
    ELSE
        identified := coalesce(stored = p_verified_hash AND person.deactivated_at IS NULL, false);
    END IF;
    IF NOT identified THEN
        PERFORM public.record_event(inv.company_id, kind || '.accepted', NULL, inv.id, 'denied', p_correlation);
        IF inv.failed_attempts >= 5 THEN
            UPDATE public.invitations i SET status = 'locked', closed_at = clock_timestamp() WHERE i.id = inv.id;
            PERFORM public.record_event(inv.company_id, kind || '.cancelled', NULL, inv.id, 'succeeded',
                                        p_correlation);
            RETURN 'cancelled';
        END IF;
        RETURN 'refused';
    END IF;

    SELECT * INTO link FROM public.company_memberships m
        WHERE m.company_id = inv.company_id AND m.user_id = person.id;
    SELECT m.role INTO issuer_role FROM public.company_memberships m
        WHERE m.company_id = inv.company_id AND m.user_id = inv.invited_by;
    -- Um convite não serve para mudar o perfil de quem já entrou, nem para um administrador alcançar
    -- quem é, ou foi, proprietário ou administrador.
    IF link.user_id IS NOT NULL AND inv.invited_by IS NOT NULL AND (
        (link.deactivated_at IS NULL AND stored IS NOT NULL)
        OR (issuer_role = 'admin' AND link.role::text IN ('owner', 'admin'))) THEN
        PERFORM public.record_withdrawn(inv.id, p_correlation);
        RETURN 'withdrawn';
    END IF;

    IF person.id IS NULL THEN
        INSERT INTO public.users (email, name) VALUES (inv.email, p_name) RETURNING * INTO person;
    END IF;
    IF p_new_hash IS NOT NULL THEN
        INSERT INTO public.user_credentials (user_id, password_hash) VALUES (person.id, p_new_hash);
    END IF;
    -- O perfil é o do convite, e as permissões adicionais voltam desligadas.
    INSERT INTO public.company_memberships (company_id, user_id, role) VALUES (inv.company_id, person.id, inv.role)
        ON CONFLICT (company_id, user_id) DO UPDATE SET role = excluded.role, can_view_costs = false,
            can_curate = false, deactivated_at = NULL, updated_at = now();
    UPDATE public.unit_memberships um SET deactivated_at = now(), updated_at = now()
        WHERE um.company_id = inv.company_id AND um.user_id = person.id AND um.deactivated_at IS NULL
          AND um.unit_id NOT IN (SELECT iu.unit_id FROM public.invitation_units iu WHERE iu.invitation_id = inv.id);
    INSERT INTO public.unit_memberships (unit_id, user_id, company_id)
        SELECT iu.unit_id, person.id, inv.company_id FROM public.invitation_units iu WHERE iu.invitation_id = inv.id
        ON CONFLICT (unit_id, user_id) DO UPDATE SET deactivated_at = NULL, updated_at = now()
            WHERE unit_memberships.deactivated_at IS NOT NULL;
    UPDATE public.invitations i SET status = 'accepted', closed_at = clock_timestamp(), accepted_by = person.id
        WHERE i.id = inv.id;
    PERFORM public.clear_attempts('invitation', inv.email);
    PERFORM public.record_event(inv.company_id, kind || '.accepted', person.id, inv.id, 'succeeded', p_correlation);
    PERFORM public.record_event(
        inv.company_id,
        CASE WHEN link.user_id IS NULL THEN 'membership.created'
             WHEN link.deactivated_at IS NOT NULL THEN 'membership.reactivated'
             ELSE 'membership.changed' END,
        person.id, person.id, 'succeeded', p_correlation);
    RETURN 'accepted';
END $$
"""

_BEGIN_SIGN_IN = """
CREATE FUNCTION begin_sign_in(p_email text) RETURNS TABLE (wait_seconds integer, password_hash text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    -- Conta mesmo que a conta não exista: a resposta não pode ser diferente.
    wait_seconds := public.reserve_attempt('sign_in', p_email);
    IF wait_seconds = 0 THEN
        SELECT c.password_hash INTO password_hash FROM public.user_credentials c
            JOIN public.users u ON u.id = c.user_id WHERE u.email = p_email AND u.deactivated_at IS NULL;
    END IF;
    RETURN NEXT;
END $$
"""

_FINISH_SIGN_IN = """
CREATE FUNCTION finish_sign_in(p_email text, p_verified_hash text, p_renewed_hash text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    person uuid;
BEGIN
    SELECT u.id INTO person FROM public.users u JOIN public.user_credentials c ON c.user_id = u.id
        WHERE u.email = p_email AND u.deactivated_at IS NULL AND c.password_hash = p_verified_hash;
    IF person IS NOT NULL THEN
        PERFORM public.clear_attempts('sign_in', p_email);
        -- A mesma senha, com o custo de cálculo atual.
        UPDATE public.user_credentials c SET password_hash = p_renewed_hash, updated_at = now()
            WHERE c.user_id = person AND c.password_hash = p_verified_hash AND p_renewed_hash IS NOT NULL;
    END IF;
    RETURN person;
END $$
"""

# Quem convida precisa saber se a pessoa já entrou nesta empresa. Só responde sobre a empresa do
# contexto, e só a quem administra pessoas.
_PARTICIPATES = """
CREATE FUNCTION already_participates(p_email text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT public.actor_role() IN ('owner', 'admin') AND EXISTS (
        SELECT FROM public.company_memberships m JOIN public.users u ON u.id = m.user_id
        JOIN public.user_credentials c ON c.user_id = u.id
        WHERE m.company_id = public.actor_company() AND u.email = p_email AND m.deactivated_at IS NULL)
$$
"""

_INTERNAL = {
    "record_event(uuid, text, uuid, uuid, text, uuid)": _RECORD,
    "reserve_attempt(text, text)": _RESERVE,
    "clear_attempts(text, text)": _CLEAR,
    "invitation_state(uuid)": _STATE,
    "record_withdrawn(uuid, uuid)": _REFUSED,
}
_CALLABLE = {
    "view_invitation(bytea)": _VIEW,
    "begin_acceptance(bytea, uuid)": _BEGIN,
    "finish_acceptance(bytea, text, text, text, uuid)": _FINISH,
    "begin_sign_in(text)": _BEGIN_SIGN_IN,
    "finish_sign_in(text, text, text)": _FINISH_SIGN_IN,
    "already_participates(text)": _PARTICIPATES,
}


def upgrade() -> None:
    for statement in (*_INTERNAL.values(), *_CALLABLE.values()):
        op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join((*_INTERNAL, *_CALLABLE))} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_CALLABLE)} TO {_API}")

    op.execute("DROP POLICY manager_creates ON company_memberships")
    op.execute(f"REVOKE INSERT ON company_memberships FROM {_API}")
    # Um vínculo desativado sai do alcance da API: a pessoa só volta por um novo convite.
    op.execute(
        f"ALTER POLICY manager_changes ON company_memberships USING ({_IN_COMPANY} AND {_MANAGES} "
        "AND deactivated_at IS NULL)"
    )


def downgrade() -> None:
    rule = f"{_IN_COMPANY} AND {_MANAGES}"
    op.execute(f"ALTER POLICY manager_changes ON company_memberships USING ({rule})")
    op.execute(f"GRANT INSERT ON company_memberships TO {_API}")
    op.execute(f"CREATE POLICY manager_creates ON company_memberships FOR INSERT TO {_API} WITH CHECK ({rule})")
    op.execute(f"DROP FUNCTION {', '.join((*_CALLABLE, *_INTERNAL))}")
