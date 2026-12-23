"""Entrar em uma empresa exige uma senha conferida depois da última mudança do vínculo.

Revisão: 0012
Anterior: 0011

`company_memberships.access_since` guarda quando o vínculo ou o perfil mudou pela última vez, e só o
gatilho o preenche. A hora da senha passa a ser a do começo da conferência: na 0010 era a da gravação da
sessão, e um login demorado parecia posterior a uma mudança feita no meio dele.

Também aqui: cada código trocado tem o próprio prazo para sair, só o código atual inicia uma saída
geral, e a sessão guarda o limite de inatividade, que os gatilhos não conheciam.

**Atualizar encerra as sessões abertas.** O banco não sabe quando os vínculos existentes mudaram, então
eles recebem o instante da migração. Motivos e alternativas em docs/SESSIONS.md.
"""

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_IN_FLIGHT = "interval '2 minutes'"

# --- vínculos -----------------------------------------------------------------------------------

# Um gatilho BEFORE roda depois de obter a linha, então o horário é o de depois da espera. now() seria o
# do começo da transação, e um login feito durante a espera pareceria mais novo que a mudança.
# Qualquer outro valor é desfeito: nem o administrador recua a data com um UPDATE comum.
_MARK = """
CREATE FUNCTION mark_access_change() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    IF TG_OP = 'INSERT' OR (OLD.company_id, OLD.user_id, OLD.role, OLD.deactivated_at IS NULL)
        IS DISTINCT FROM (NEW.company_id, NEW.user_id, NEW.role, NEW.deactivated_at IS NULL) THEN
        NEW.access_since := clock_timestamp();
    ELSE
        NEW.access_since := OLD.access_since;
    END IF;
    RETURN NEW;
END $$
"""

# --- entrada ------------------------------------------------------------------------------------

# A hora sai daqui porque a senha ainda não foi conferida: o cálculo e a gravação só podem ser depois.
_BEGIN_SIGN_IN = """
CREATE FUNCTION begin_sign_in(p_email text)
RETURNS TABLE (wait_seconds integer, password_hash text, started_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    -- Conta mesmo que a conta não exista: a resposta não pode ser diferente.
    wait_seconds := public.reserve_attempt('sign_in', p_email);
    started_at := clock_timestamp();
    IF wait_seconds = 0 THEN
        SELECT c.password_hash INTO password_hash FROM public.user_credentials c
            JOIN public.users u ON u.id = c.user_id WHERE u.email = p_email AND u.deactivated_at IS NULL;
    END IF;
    RETURN NEXT;
END $$
"""

# Como na 0010, com três diferenças: a sessão conta desde a hora da senha, a única empresa só é escolhida
# se o vínculo for mais antigo que ela, e o limite de inatividade fica guardado. Uma hora no futuro é
# recusada pela regra que não deixa a atividade ser anterior à abertura.
_OPEN = """
CREATE FUNCTION open_session(p_email text, p_verified_hash text, p_renewed_hash text, p_confirmed_at timestamptz,
                             p_token bytea, p_hours integer, p_idle integer, p_seller_idle integer,
                             p_correlation uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    person uuid;
    available uuid[];
    chosen public.company_memberships;
    created uuid;
BEGIN
    -- Limpeza sem agendador: cada login leva até 100 sessões vencidas há mais de um dia.
    DELETE FROM public.sessions s WHERE s.id IN (
        SELECT o.id FROM public.sessions o WHERE o.expires_at < clock_timestamp() - interval '24 hours'
        LIMIT 100 FOR UPDATE SKIP LOCKED);

    -- Daqui em diante, ninguém bloqueia a pessoa nem muda os vínculos dela até a sessão existir. Quem
    -- mudar depois já encontra a sessão e a encerra.
    PERFORM FROM public.users u WHERE u.email = p_email FOR SHARE;
    SELECT u.id INTO person FROM public.users u JOIN public.user_credentials c ON c.user_id = u.id
        WHERE u.email = p_email AND u.deactivated_at IS NULL AND c.password_hash = p_verified_hash;
    IF person IS NULL THEN
        RETURN NULL;
    END IF;
    PERFORM FROM public.company_memberships m WHERE m.user_id = person ORDER BY m.company_id FOR SHARE;
    PERFORM FROM public.companies c WHERE c.id IN (
        SELECT m.company_id FROM public.company_memberships m WHERE m.user_id = person) ORDER BY c.id FOR SHARE;
    available := ARRAY(
        SELECT m.company_id FROM public.company_memberships m JOIN public.companies c ON c.id = m.company_id
        WHERE m.user_id = person AND m.deactivated_at IS NULL AND c.deactivated_at IS NULL);
    -- Com uma só empresa, não há o que escolher, a não ser que o vínculo tenha mudado durante o login.
    IF cardinality(available) = 1 THEN
        SELECT * INTO chosen FROM public.company_memberships m
            WHERE m.company_id = available[1] AND m.user_id = person AND m.access_since < p_confirmed_at;
    END IF;

    INSERT INTO public.sessions (token_hash, user_id, company_id, created_at, expires_at, last_activity_at,
                                 password_confirmed_at, idle_minutes)
        VALUES (p_token, person, chosen.company_id, p_confirmed_at, p_confirmed_at + p_hours * interval '1 hour',
                clock_timestamp(), p_confirmed_at,
                least(CASE chosen.role WHEN 'seller' THEN p_seller_idle ELSE p_idle END, 60))
        RETURNING id INTO created;
    PERFORM public.clear_attempts('sign_in', p_email);
    -- A mesma senha, com o custo de cálculo atual.
    UPDATE public.user_credentials c SET password_hash = p_renewed_hash, updated_at = now()
        WHERE c.user_id = person AND c.password_hash = p_verified_hash AND p_renewed_hash IS NOT NULL;
    PERFORM public.record_account_event(person, 'session.opened', 'succeeded', created, p_correlation);
    RETURN CASE WHEN chosen.company_id IS NULL THEN 'company' ELSE 'ready' END;
END $$
"""

# --- funções internas das sessões ---------------------------------------------------------------

_IS_IDLE = """
CREATE OR REPLACE FUNCTION session_is_idle(p_session public.sessions, p_idle integer, p_seller_idle integer)
RETURNS boolean LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
    current_role_name text;
BEGIN
    SELECT m.role INTO current_role_name FROM public.company_memberships m
        WHERE m.company_id = p_session.company_id AND m.user_id = p_session.user_id;
    -- Os gatilhos não conhecem a configuração: para eles, vale o limite guardado ao entrar na empresa. O
    -- perfil já é o novo a esta altura, e não serviria. 60 minutos é o teto em qualquer caso.
    RETURN p_session.last_activity_at + interval '1 minute' * least(coalesce(
        CASE current_role_name WHEN 'seller' THEN p_seller_idle ELSE p_idle END, p_session.idle_minutes), 60)
        <= clock_timestamp();
END $$
"""

_STEP = """
CREATE OR REPLACE FUNCTION session_step(p_session public.sessions, p_idle integer, p_seller_idle integer) RETURNS text
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    IF p_session.id IS NULL THEN
        RETURN 'none';
    ELSIF p_session.ended_at IS NOT NULL THEN
        RETURN CASE p_session.end_reason WHEN 'idle' THEN 'expired' ELSE 'ended' END;
    ELSIF p_session.expires_at <= clock_timestamp() THEN
        RETURN 'expired';
    ELSIF NOT EXISTS (SELECT FROM public.users u WHERE u.id = p_session.user_id AND u.deactivated_at IS NULL) THEN
        RETURN 'ended';
    -- O gatilho já encerra estas sessões. Conferir de novo cobre o dia em que ele falhar.
    ELSIF p_session.company_id IS NOT NULL AND NOT EXISTS (
        SELECT FROM public.company_memberships m JOIN public.companies c ON c.id = m.company_id
        WHERE m.company_id = p_session.company_id AND m.user_id = p_session.user_id
          AND m.deactivated_at IS NULL AND c.deactivated_at IS NULL
          AND m.access_since < p_session.password_confirmed_at) THEN
        RETURN 'ended';
    ELSIF public.session_is_idle(p_session, p_idle, p_seller_idle) THEN
        RETURN 'idle';
    END IF;
    RETURN CASE WHEN p_session.company_id IS NULL THEN 'company' ELSE 'ready' END;
END $$
"""

# O único lugar que aceita um código já trocado, e só devolve a sessão dele. As duas listas andam juntas:
# a posição do código é a da hora em que ele foi trocado.
_TO_LEAVE = f"""
CREATE OR REPLACE FUNCTION session_to_leave(p_token bytea) RETURNS uuid LANGUAGE sql SET search_path = '' AS $$
    SELECT s.id FROM public.sessions s WHERE s.token_hash = p_token
    UNION ALL
    SELECT s.id FROM public.sessions s
        WHERE s.retired_token_hashes @> ARRAY[p_token]
          AND s.retired_at[array_position(s.retired_token_hashes, p_token)] > clock_timestamp() - {_IN_FLIGHT}
    LIMIT 1
$$
"""  # noqa: S608 (só constantes daqui)

# --- funções que a API pode chamar --------------------------------------------------------------

# 'reauthenticate' só aparece para quem tem um vínculo ativo na empresa pedida: os outros casos continuam
# com a mesma recusa. Nenhuma das duas respostas toca na sessão.
_CHOOSE = f"""
CREATE OR REPLACE FUNCTION choose_company(p_token bytea, p_new_token bytea, p_company uuid, p_idle integer,
                                          p_seller_idle integer, p_correlation uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
    link public.company_memberships;
    current_step text;
    moment timestamptz;
BEGIN
    IF p_new_token IS NULL OR p_new_token = p_token THEN
        RAISE EXCEPTION 'O código da sessão precisa mudar.' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    PERFORM FROM public.users u WHERE u.id = known.user_id FOR SHARE;
    PERFORM FROM public.company_memberships m
        WHERE m.company_id = p_company AND m.user_id = known.user_id FOR SHARE;
    PERFORM FROM public.companies c WHERE c.id = p_company FOR SHARE;
    -- Só agora a própria sessão. Se outra requisição trocou o código, ele não é mais encontrado.
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token FOR UPDATE;
    current_step := public.session_step(known, p_idle, p_seller_idle);
    IF current_step NOT IN ('company', 'ready') THEN
        RETURN CASE current_step WHEN 'idle' THEN 'expired' ELSE current_step END;
    END IF;
    SELECT m.* INTO link FROM public.company_memberships m JOIN public.companies c ON c.id = m.company_id
        WHERE m.company_id = p_company AND m.user_id = known.user_id
          AND m.deactivated_at IS NULL AND c.deactivated_at IS NULL;
    -- No mesmo instante não dá para saber o que veio antes: na dúvida, a senha é pedida de novo.
    IF link.user_id IS NULL OR link.access_since >= known.password_confirmed_at THEN
        PERFORM public.record_account_event(
            known.user_id, 'session.company_chosen', 'denied', known.id, p_correlation);
        RETURN CASE WHEN link.user_id IS NULL THEN 'refused' ELSE 'reauthenticate' END;
    END IF;
    moment := clock_timestamp();
    UPDATE public.sessions s SET company_id = p_company, token_hash = p_new_token,
        idle_minutes = least(CASE link.role WHEN 'seller' THEN p_seller_idle ELSE p_idle END, 60),
        -- Cada código leva a própria hora: uma troca nova não prolonga os anteriores. No máximo cinco,
        -- para o campo não crescer sem limite.
        (retired_token_hashes, retired_at) = (
            SELECT coalesce(array_agg(k.hash ORDER BY k.position), '{{}}') || s.token_hash,
                   coalesce(array_agg(k.at ORDER BY k.position), '{{}}') || moment
            FROM (SELECT * FROM unnest(s.retired_token_hashes, s.retired_at) WITH ORDINALITY AS r (hash, at, position)
                  WHERE r.at > moment - {_IN_FLIGHT} ORDER BY r.position DESC LIMIT 4) AS k),
        last_activity_at = greatest(s.last_activity_at, least(moment, s.expires_at))
        WHERE s.id = known.id RETURNING * INTO known;
    PERFORM public.record_account_event(
        known.user_id, 'session.company_chosen', 'succeeded', known.id, p_correlation);
    RETURN public.session_step(known, p_idle, p_seller_idle);
END $$
"""  # noqa: S608 (só constantes daqui)

# Só o código atual inicia uma saída geral. Ele é conferido antes de esperar a trava; daí em diante vale o
# identificador, então uma troca que termine durante a espera não desfaz um pedido já aceito.
_CLOSE_ALL = """
CREATE OR REPLACE FUNCTION close_all_sessions(p_token bytea, p_idle integer, p_seller_idle integer,
                                              p_correlation uuid, OUT step text, OUT total integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
    asked uuid;
    replaced boolean := false;
BEGIN
    total := 0;
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_token;
    IF known.id IS NULL THEN
        asked := public.session_to_leave(p_token);
        replaced := asked IS NOT NULL;
    ELSE
        asked := known.id;
        PERFORM FROM public.users u WHERE u.id = known.user_id FOR NO KEY UPDATE;
    END IF;
    SELECT * INTO known FROM public.sessions s WHERE s.id = asked;
    step := public.session_step(known, p_idle, p_seller_idle);
    IF step NOT IN ('company', 'ready') THEN
        step := CASE step WHEN 'idle' THEN 'expired' ELSE step END;
        RETURN;
    ELSIF replaced THEN
        step := 'replaced';  -- nada foi encerrado: o navegador já tem o código novo e pode repetir
        RETURN;
    END IF;
    total := public.end_sessions(known.user_id, NULL, 'all_signed_out', p_idle, p_seller_idle, p_correlation);
    PERFORM public.record_account_event(known.user_id, 'session.all_closed', 'succeeded', known.id, p_correlation);
END $$
"""

_OLD_OPEN = "open_session(text, text, text, bytea, integer, uuid)"
_NEW_OPEN = "open_session(text, text, text, timestamptz, bytea, integer, integer, integer, uuid)"


def _replace_sign_in(begin: str, opening: str, *, old: str, new: str) -> None:
    """A resposta de uma e os argumentos da outra mudam, então não basta CREATE OR REPLACE."""
    op.execute(f"DROP FUNCTION begin_sign_in(text), {old}")
    op.execute(begin)
    op.execute(opening)
    op.execute(f"REVOKE EXECUTE ON FUNCTION begin_sign_in(text), {new} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION begin_sign_in(text), {new} TO {_API}")


def upgrade() -> None:
    op.execute("LOCK TABLE sessions, company_memberships IN ACCESS EXCLUSIVE MODE")
    # Antes das datas novas, com a função que já existe: as vencidas não viram revogadas.
    op.execute("SELECT end_sessions(u.id, NULL, 'access_changed', NULL, NULL, (SELECT gen_random_uuid())) FROM users u")

    # A tabela já está bloqueada, então o valor padrão preenche os vínculos com um instante posterior a
    # qualquer senha conferida até aqui.
    op.add_column(
        "company_memberships",
        sa.Column(
            "access_since", sa.DateTime(timezone=True), server_default=sa.text("clock_timestamp()"), nullable=False
        ),
    )
    op.execute(_MARK)
    op.execute("REVOKE EXECUTE ON FUNCTION mark_access_change() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER mark_access_change BEFORE INSERT OR UPDATE ON company_memberships "
        "FOR EACH ROW EXECUTE FUNCTION mark_access_change()"
    )

    # Não há como saber a hora de cada código antigo, e as sessões deles acabaram de ser encerradas.
    op.drop_constraint(op.f("ck_sessions_rotated_with_retired"), "sessions", type_="check")
    op.drop_column("sessions", "rotated_at")
    op.execute("UPDATE sessions SET retired_token_hashes = '{}' WHERE retired_token_hashes <> '{}'")
    op.add_column(
        "sessions",
        sa.Column(
            "retired_at",
            postgresql.ARRAY(sa.DateTime(timezone=True)),
            server_default=sa.text("'{}'::timestamptz[]"),
            nullable=False,
        ),
    )
    op.create_check_constraint(
        op.f("ck_sessions_retired_with_time"), "sessions", "cardinality(retired_at) = cardinality(retired_token_hashes)"
    )
    # 60 só preenche as sessões que já existiam. Daqui em diante, quem abre informa o limite.
    op.add_column("sessions", sa.Column("idle_minutes", sa.SmallInteger(), server_default="60", nullable=False))
    op.alter_column("sessions", "idle_minutes", server_default=None)
    op.create_check_constraint(
        op.f("ck_sessions_idle_limit_allowed"), "sessions", "idle_minutes >= 1 AND idle_minutes <= 60"
    )

    for statement in (_IS_IDLE, _STEP, _TO_LEAVE, _CHOOSE, _CLOSE_ALL):
        op.execute(statement)
    _replace_sign_in(_BEGIN_SIGN_IN, _OPEN, old=_OLD_OPEN, new=_NEW_OPEN)


def downgrade() -> None:
    def previous(number: str):
        return context.script.get_revision(number).module

    op.execute("LOCK TABLE sessions, company_memberships IN ACCESS EXCLUSIVE MODE")
    _replace_sign_in(previous("0008")._BEGIN_SIGN_IN, previous("0010")._OPEN, old=_NEW_OPEN, new=_OLD_OPEN)

    op.drop_constraint(op.f("ck_sessions_idle_limit_allowed"), "sessions", type_="check")
    op.drop_constraint(op.f("ck_sessions_retired_with_time"), "sessions", type_="check")
    op.drop_column("sessions", "idle_minutes")
    op.drop_column("sessions", "retired_at")
    # Na 0011 uma só data vale para todos: devolver os códigos prolongaria os mais antigos.
    op.execute("UPDATE sessions SET retired_token_hashes = '{}' WHERE retired_token_hashes <> '{}'")
    op.add_column("sessions", sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        op.f("ck_sessions_rotated_with_retired"),
        "sessions",
        "(rotated_at IS NULL) = (cardinality(retired_token_hashes) = 0)",
    )
    old = previous("0011")
    for statement in (old._IS_IDLE, old._STEP, old._TO_LEAVE, old._CHOOSE, old._CLOSE_ALL):
        op.execute(statement.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"))

    op.execute("DROP TRIGGER mark_access_change ON company_memberships")
    op.execute("DROP FUNCTION mark_access_change()")
    op.drop_column("company_memberships", "access_since")
