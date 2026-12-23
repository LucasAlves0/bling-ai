"""Só uma recusa conta contra o convite, e a lista de pendentes diz o que o link diz.

Revisão: 0009
Anterior: 0008

Na 0008, a tentativa era somada em `failed_attempts` antes de a senha ser conferida, e só a conclusão
encerrava o convite. Uma queda entre as duas, na quinta tentativa, o deixava "pending" para sempre e
sem nenhuma tentativa. Agora a soma acontece na conclusão, junto com o registro da recusa.

O que limita os pedidos simultâneos é a espera, que continua contada antes. Ela passa a considerar as
recusas do próprio convite: quem chega à última tentativa tem pelo menos 60 segundos sem concorrentes,
mais que os 30 de limite de uma consulta.
"""

from alembic import context, op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

_API = "bling_ai_api"

# Como na 0008, com `p_already`: as recusas que o convite já tem, mesmo que a contagem por e-mail
# tenha sumido depois de 24 horas.
_RESERVE = """
CREATE FUNCTION reserve_attempt(p_purpose text, p_email text, p_already integer DEFAULT 0) RETURNS integer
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
    total := greatest(known.failures, p_already) + 1;
    UPDATE public.password_attempts a SET failures = total, last_attempt_at = moment,
        blocked_until = CASE WHEN total >= 3
            THEN moment + least(900, 15 * power(2, least(total, 12) - 3)) * interval '1 second' END
        WHERE a.purpose = p_purpose AND a.email_hash = subject;
    RETURN 0;
END $$
"""

# Como na 0008, sem gravar nada no convite: uma interrupção depois daqui só faz esperar.
_BEGIN = """
CREATE OR REPLACE FUNCTION begin_acceptance(p_token bytea, p_correlation uuid)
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
    ELSIF state = 'pending' THEN
        wait_seconds := public.reserve_attempt('invitation', inv.email, inv.failed_attempts);
        IF wait_seconds > 0 THEN
            state := 'wait';
        ELSE
            state := 'ready';
            SELECT c.password_hash INTO password_hash FROM public.user_credentials c
                JOIN public.users u ON u.id = c.user_id WHERE u.email = inv.email;
        END IF;
    END IF;
    RETURN NEXT;
END $$
"""

# Como na 0008, somando a recusa aqui. A quinta encerra o convite no mesmo comando.
_FINISH = """
CREATE OR REPLACE FUNCTION finish_acceptance(p_token bytea, p_name text, p_new_hash text, p_verified_hash text,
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
        IF inv.failed_attempts >= 4 THEN
            UPDATE public.invitations i SET failed_attempts = i.failed_attempts + 1, status = 'locked',
                closed_at = clock_timestamp() WHERE i.id = inv.id;
            PERFORM public.record_event(inv.company_id, kind || '.cancelled', NULL, inv.id, 'succeeded',
                                        p_correlation);
            RETURN 'cancelled';
        END IF;
        UPDATE public.invitations i SET failed_attempts = i.failed_attempts + 1 WHERE i.id = inv.id;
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

# A situação de verdade, para quem convida. A pessoa que entrou por outro caminho só é informada aqui:
# na página, isso revelaria a quem tem o link que a conta existe.
_PENDING_STATES = """
CREATE FUNCTION pending_states() RETURNS TABLE (invitation_id uuid, state text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT i.id, CASE WHEN s.state = 'pending' AND EXISTS (
            SELECT FROM public.company_memberships m JOIN public.users u ON u.id = m.user_id
            JOIN public.user_credentials c ON c.user_id = u.id
            WHERE m.company_id = i.company_id AND u.email = i.email AND m.deactivated_at IS NULL)
        THEN 'withdrawn' ELSE s.state END
    FROM public.invitations i, LATERAL (SELECT public.invitation_state(i.id)) AS s (state)
    WHERE i.company_id = public.actor_company() AND i.status = 'pending'
      AND (public.actor_role() = 'owner' OR (public.actor_role() = 'admin' AND i.role::text IN ('manager', 'seller')))
$$
"""


def upgrade() -> None:
    op.execute("DROP FUNCTION reserve_attempt(text, text)")
    for statement in (_RESERVE, _BEGIN, _FINISH, _PENDING_STATES):
        op.execute(statement)
    op.execute("REVOKE EXECUTE ON FUNCTION reserve_attempt(text, text, integer), pending_states() FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION pending_states() TO {_API}")
    # Cada recusa está na trilha; o que passar disso foi uma interrupção. Os presos voltam a valer.
    op.execute(
        "UPDATE invitations i SET failed_attempts = (SELECT count(*) FROM audit_events e "
        "WHERE e.company_id = i.company_id AND e.resource_id = i.id AND e.outcome = 'denied' "
        "AND e.action IN ('invitation.accepted', 'activation.accepted')) WHERE i.status = 'pending'"
    )
    op.create_check_constraint(
        op.f("ck_invitations_pending_has_attempts"), "invitations", "status <> 'pending' OR failed_attempts < 5"
    )


def downgrade() -> None:
    previous = context.script.get_revision(down_revision).module
    op.drop_constraint(op.f("ck_invitations_pending_has_attempts"), "invitations", type_="check")
    op.execute("DROP FUNCTION pending_states(), reserve_attempt(text, text, integer)")
    op.execute(previous._RESERVE)
    op.execute("REVOKE EXECUTE ON FUNCTION reserve_attempt(text, text) FROM PUBLIC")
    for statement in (previous._BEGIN, previous._FINISH):
        op.execute(statement.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"))
