"""Alertas da loja: regras com versões, a avaliação do worker e a lista de cada pessoa.

Revisão: 0052
Anterior: 0051

- Uma versão nunca muda de conteúdo: editar cria outra. Só `active_since` anda, e um alerta mais velho do que ele não
  aparece. Religar nunca ressuscita o que ficou para trás.
- `alert_applies` é a única dona da pergunta "isto vale agora?". Ela roda ao criar e de novo a cada leitura.
- Quem recebe é um perfil, e não uma pessoa: quem perde o perfil ou a unidade deixa de ver na leitura seguinte.
- Nada sai do Teseu: não há destino externo nesta migração nem no código.
"""

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision = "0052"
down_revision = "0051"
branch_labels = None
depends_on = None

_API, _WORKER = "bling_ai_api", "bling_ai_worker"
_AUDITED = (
    "'alert_rule.saved', 'alert_rule.activated', 'alert_rule.paused', 'alert_rule.archived', 'alert_settings.changed'"
)

_INTERNAL = {
    "alert_unit(pos_orders)": """
CREATE FUNCTION alert_unit(o public.pos_orders) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT u.id FROM public.bling_store_links k JOIN public.units u ON u.company_id = k.company_id AND u.id = k.unit_id
    WHERE k.company_id = o.company_id AND k.connector = o.connector AND k.external_id = o.store_ref
      AND k.ended_at IS NULL AND public.bling_link_holds(k.company_id, k.connector, k.generation, k.account_id)
    LIMIT 1
$$
""",
    # Quando aconteceu o que a regra procura. Em uma venda parada, o instante em que ela passou do tempo.
    "alert_moment(alert_rules, pos_orders)": """
CREATE FUNCTION alert_moment(r public.alert_rules, o public.pos_orders) RETURNS timestamptz
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT CASE r.kind WHEN 'new_sale' THEN o.created_at
        WHEN 'stalled_sale'
            THEN greatest(o.last_event_at, o.changed_at, o.created_at) + make_interval(mins => r.minutes)
        ELSE coalesce(o.changed_at, o.created_at) END
$$
""",
    # Uma venda parada que se mexeu e parou de novo é outro caso. Nos outros tipos, uma vez por venda e basta.
    "alert_occurrence(alert_rules, pos_orders)": """
CREATE FUNCTION alert_occurrence(r public.alert_rules, o public.pos_orders) RETURNS bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT CASE r.kind WHEN 'stalled_sale'
        THEN extract(epoch FROM greatest(o.last_event_at, o.changed_at, o.created_at))::bigint ELSE 0 END
$$
""",
    # Uma venda em dúvida, de outra conexão ou de outra unidade nunca vale. Parada, só se o Bling a confirmou há pouco:
    # sem isso, uma queda dos avisos pareceria uma loja inteira parada.
    "alert_applies(alert_rules, pos_orders)": """
CREATE FUNCTION alert_applies(r public.alert_rules, o public.pos_orders) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT coalesce(o.company_id = r.company_id AND o.doubt IS NULL AND o.observed_at IS NOT NULL
        AND EXISTS (SELECT FROM public.bling_connections c WHERE c.company_id = o.company_id
                        AND c.connector = o.connector AND c.generation = o.generation AND c.status = 'active')
        AND (r.unit_id IS NULL OR r.unit_id = public.alert_unit(o))
        AND CASE r.kind
            WHEN 'new_sale' THEN o.stage::text IN ('open', 'finished')
            WHEN 'cancelled_sale' THEN o.stage::text IN ('cancelled', 'deleted')
            WHEN 'high_value' THEN o.stage::text IN ('open', 'finished') AND o.total >= r.amount
            WHEN 'stalled_sale' THEN o.stage = 'open' AND public.alert_moment(r, o) < clock_timestamp()
                AND o.observed_at > clock_timestamp() - interval '30 minutes'
            ELSE false END, false)
$$
""",
}

_FOR_API = {
    "set_alerts(boolean)": """
CREATE FUNCTION set_alerts(p_on boolean) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    IF public.actor_role() IS DISTINCT FROM 'owner' THEN
        RAISE EXCEPTION 'acesso recusado' USING ERRCODE = 'insufficient_privilege';
    END IF;
    -- Ligar o que já está ligado não muda o início: os alertas de agora continuam valendo.
    INSERT INTO public.alert_settings AS s (company_id, enabled_since)
        VALUES (public.actor_company(), CASE WHEN p_on THEN clock_timestamp() END)
        ON CONFLICT (company_id) DO UPDATE SET enabled_since = CASE WHEN p_on
            THEN coalesce(s.enabled_since, excluded.enabled_since) END;
END $$
""",
    "save_alert_rule(uuid, text, text, uuid, numeric, integer, text[], text, integer, timestamptz)": """
CREATE FUNCTION save_alert_rule(p_rule uuid, p_kind text, p_title text, p_unit uuid, p_amount numeric,
    p_minutes integer, p_roles text[], p_priority text, p_cooldown integer, p_ends_at timestamptz) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    last public.alert_rules;
    made uuid;
BEGIN
    IF public.actor_role() IS DISTINCT FROM 'owner' THEN
        RAISE EXCEPTION 'acesso recusado' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF p_rule IS NULL THEN
        IF (SELECT count(DISTINCT r.rule_id) FROM public.alert_rules r
            WHERE r.company_id = company AND r.archived_at IS NULL) >= 20 THEN
            RETURN NULL;
        END IF;
    ELSE
        SELECT * INTO last FROM public.alert_rules r WHERE r.company_id = company AND r.rule_id = p_rule
            AND r.kind = p_kind AND r.archived_at IS NULL ORDER BY r.number DESC LIMIT 1;
        IF last.id IS NULL THEN RETURN NULL; END IF;
    END IF;
    IF p_unit IS NOT NULL AND NOT EXISTS (SELECT FROM public.units u
        WHERE u.id = p_unit AND u.company_id = company AND u.deactivated_at IS NULL) THEN
        RETURN NULL;
    END IF;
    INSERT INTO public.alert_rules (company_id, rule_id, number, kind, title, unit_id, amount, minutes, roles, priority,
            cooldown_minutes, ends_at)
        VALUES (company, coalesce(p_rule, uuidv7()), coalesce(last.number, 0) + 1, p_kind, p_title, p_unit, p_amount,
            p_minutes, p_roles, p_priority, p_cooldown, p_ends_at)
        RETURNING id INTO made;
    RETURN made;
END $$
""",
    # Quantas vendas dos últimos dias se encaixam na regra como estão hoje. Não refaz o passado: é uma estimativa.
    "simulate_alert_rule(uuid, integer)": """
CREATE FUNCTION simulate_alert_rule(p_version uuid, p_days integer, OUT matches integer, OUT busiest integer,
    OUT doubtful integer, OUT numbers text[])
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    rule public.alert_rules;
    since timestamptz := clock_timestamp() - make_interval(days => p_days);
BEGIN
    IF public.actor_role() IS DISTINCT FROM 'owner' THEN
        RAISE EXCEPTION 'acesso recusado' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF p_days NOT BETWEEN 1 AND 30 THEN RAISE EXCEPTION 'periodo invalido' USING ERRCODE = 'check_violation'; END IF;
    UPDATE public.alert_rules r SET simulated_at = clock_timestamp()
        WHERE r.id = p_version AND r.company_id = public.actor_company() AND r.archived_at IS NULL
        RETURNING * INTO rule;
    IF rule.id IS NULL THEN RETURN; END IF;
    WITH fits AS (
        SELECT o.number, public.alert_moment(rule, o) AS at FROM public.pos_orders o
        WHERE o.company_id = rule.company_id AND greatest(o.last_event_at, o.changed_at, o.created_at) > since
          AND public.alert_applies(rule, o) AND public.alert_moment(rule, o) > since
    ), days AS (SELECT count(*) AS times FROM fits GROUP BY floor(extract(epoch FROM clock_timestamp() - at) / 86400))
    SELECT (SELECT count(*) FROM fits), coalesce((SELECT max(times) FROM days), 0),
        ARRAY(SELECT f.number::text FROM fits f WHERE f.number IS NOT NULL ORDER BY f.at DESC LIMIT 5)
        INTO matches, busiest, numbers;
    SELECT count(*) INTO doubtful FROM public.pos_orders o WHERE o.company_id = rule.company_id
        AND greatest(o.last_event_at, o.changed_at, o.created_at) > since AND o.doubt IS NOT NULL;
END $$
""",
    # Falso: a versão não é a mais nova, não foi simulada, já venceu ou a unidade fechou.
    "activate_alert_rule(uuid)": """
CREATE FUNCTION activate_alert_rule(p_version uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    chosen public.alert_rules;
BEGIN
    IF public.actor_role() IS DISTINCT FROM 'owner' THEN
        RAISE EXCEPTION 'acesso recusado' USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT * INTO chosen FROM public.alert_rules r WHERE r.id = p_version AND r.company_id = company
        AND r.archived_at IS NULL AND r.simulated_at IS NOT NULL
        AND (r.ends_at IS NULL OR r.ends_at > clock_timestamp())
        AND (r.unit_id IS NULL
            OR EXISTS (SELECT FROM public.units u WHERE u.id = r.unit_id AND u.deactivated_at IS NULL))
        AND NOT EXISTS (SELECT FROM public.alert_rules n WHERE n.rule_id = r.rule_id AND n.number > r.number);
    IF chosen.id IS NULL THEN RETURN false; END IF;
    IF chosen.active_since IS NOT NULL THEN RETURN true; END IF;
    UPDATE public.alert_rules r SET active_since = CASE WHEN r.id = chosen.id THEN clock_timestamp() END
        WHERE r.company_id = company AND r.rule_id = chosen.rule_id;
    RETURN true;
END $$
""",
    "stop_alert_rule(uuid, boolean)": """
CREATE FUNCTION stop_alert_rule(p_rule uuid, p_archive boolean) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    IF public.actor_role() IS DISTINCT FROM 'owner' THEN
        RAISE EXCEPTION 'acesso recusado' USING ERRCODE = 'insufficient_privilege';
    END IF;
    UPDATE public.alert_rules r SET active_since = NULL,
            archived_at = CASE WHEN p_archive THEN clock_timestamp() ELSE r.archived_at END
        WHERE r.company_id = public.actor_company() AND r.rule_id = p_rule AND r.archived_at IS NULL;
    RETURN FOUND;
END $$
""",
    # Tudo é conferido de novo aqui: empresa ligada, versão em vigor, venda como está agora, perfil e unidade.
    "my_alerts()": """
CREATE FUNCTION my_alerts()
RETURNS TABLE (id uuid, kind text, title text, priority text, sale uuid, sale_number text, total numeric, unit_id uuid,
    unit_name text, happened_at timestamptz, created_at timestamptz, more integer, held boolean, seen_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT a.id, r.kind::text, r.title::text, r.priority::text, o.id, o.number::text, o.total, u.id, u.name::text,
        a.happened_at, a.created_at,
        (SELECT count(*)::integer FROM public.alerts g WHERE g.grouped_into = a.id), a.held, e.seen_at
    FROM public.alerts a
    JOIN public.alert_settings s ON s.company_id = a.company_id
    JOIN public.alert_rules r ON r.id = a.version_id
    JOIN public.pos_orders o ON o.company_id = a.company_id AND o.id = a.sale_id
    LEFT JOIN public.units u ON u.id = public.alert_unit(o)
    LEFT JOIN public.alert_reads e ON e.alert_id = a.id
        AND e.user_id = nullif(current_setting('app.user_id', true), '')::uuid
    WHERE a.company_id = public.actor_company() AND a.grouped_into IS NULL AND a.expires_at > clock_timestamp()
      AND a.happened_at >= s.enabled_since AND a.happened_at >= r.active_since
      AND (r.ends_at IS NULL OR r.ends_at > clock_timestamp())
      AND public.actor_role()::text = ANY (r.roles)
      AND (public.actor_role() IN ('owner', 'admin') OR public.actor_reaches_unit(u.id))
      AND public.alert_applies(r, o) AND a.occurrence = public.alert_occurrence(r, o)
    ORDER BY a.held, a.created_at DESC, a.id DESC LIMIT 200
$$
""",
    "see_alerts(uuid[])": """
CREATE FUNCTION see_alerts(p_alerts uuid[]) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    seen integer;
BEGIN
    INSERT INTO public.alert_reads (company_id, alert_id, user_id)
        SELECT public.actor_company(), m.id, current_setting('app.user_id')::uuid
        FROM public.my_alerts() m WHERE m.id = ANY (p_alerts) ON CONFLICT DO NOTHING;
    GET DIAGNOSTICS seen = ROW_COUNT;
    RETURN seen;
END $$
""",
}

# Um worker por vez. O que não cabe no intervalo da regra entra calado, contado no alerta anterior da mesma unidade.
# O que passa de 60 por hora em uma empresa entra como `held`: a tela diz quantos foram, sem mostrar cada um.
_EVALUATE = """
CREATE FUNCTION evaluate_alerts() RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    turn record;
    r public.alert_rules;
    o public.pos_orders;
    place uuid;
    head uuid;
    full_hour boolean;
    made integer := 0;
    late interval;
BEGIN
    IF NOT pg_try_advisory_xact_lock(7303010) THEN RETURN 0; END IF;
    DELETE FROM public.alerts a WHERE a.created_at < clock_timestamp() - interval '30 days';
    FOR turn IN
        SELECT q AS rule, greatest(q.active_since, s.enabled_since) AS started
        FROM public.alert_rules q JOIN public.alert_settings s ON s.company_id = q.company_id
        JOIN public.companies c ON c.id = q.company_id AND c.deactivated_at IS NULL
        WHERE q.active_since IS NOT NULL AND s.enabled_since IS NOT NULL
          AND (q.ends_at IS NULL OR q.ends_at > clock_timestamp())
        ORDER BY q.priority = 'high' DESC, q.id
    LOOP
        r := turn.rule;
        -- Um alerta atrasado não ajuda ninguém. Uma venda parada continua parada, e ainda interessa.
        late := CASE r.kind WHEN 'stalled_sale' THEN interval '1 day' ELSE interval '1 hour' END;
        FOR o IN
            SELECT p.* FROM public.pos_orders p
            WHERE p.company_id = r.company_id
              AND greatest(p.last_event_at, p.changed_at, p.created_at) > clock_timestamp() - interval '2 days'
              AND public.alert_applies(r, p)
              AND public.alert_moment(r, p) > greatest(turn.started, clock_timestamp() - late)
              AND NOT EXISTS (SELECT FROM public.alerts a WHERE a.rule_id = r.rule_id AND a.sale_id = p.id
                                  AND a.occurrence = public.alert_occurrence(r, p))
            ORDER BY public.alert_moment(r, p) LIMIT 200
        LOOP
            place := public.alert_unit(o);
            SELECT a.id INTO head FROM public.alerts a
                WHERE a.version_id = r.id AND a.unit_id IS NOT DISTINCT FROM place AND a.grouped_into IS NULL
                  AND NOT a.held AND a.happened_at >= turn.started
                  AND a.created_at > clock_timestamp() - make_interval(mins => r.cooldown_minutes)
                ORDER BY a.created_at DESC LIMIT 1;
            full_hour := head IS NULL AND (SELECT count(*) FROM public.alerts a WHERE a.company_id = r.company_id
                AND a.grouped_into IS NULL AND NOT a.held
                AND a.created_at > clock_timestamp() - interval '1 hour') >= 60;
            INSERT INTO public.alerts (company_id, rule_id, version_id, sale_id, unit_id, occurrence, happened_at,
                    grouped_into, held, created_at, expires_at)
                VALUES (r.company_id, r.rule_id, r.id, o.id, place, public.alert_occurrence(r, o),
                    public.alert_moment(r, o), head, full_hour, clock_timestamp(), clock_timestamp() + interval '1 day')
                ON CONFLICT DO NOTHING;
            made := made + 1;
        END LOOP;
    END LOOP;
    RETURN made;
END $$
"""


def _previous(number: str):
    return context.script.get_revision(number).module


def _known() -> str:
    before = _previous("0043")
    return f"{before._known()}, {before._AUDITED}"


def _company() -> sa.Column:
    return sa.Column("company_id", sa.Uuid(), sa.ForeignKey("companies.id", ondelete="RESTRICT"), nullable=False)


def _checks(table: str, **rules: str) -> list[sa.CheckConstraint]:
    return [sa.CheckConstraint(rule, name=op.f(f"ck_{table}_{name}")) for name, rule in rules.items()]


def upgrade() -> None:
    moment = sa.DateTime(timezone=True)
    op.create_table(
        "alert_settings",
        _company(),
        sa.Column("enabled_since", moment, nullable=True),
        sa.PrimaryKeyConstraint("company_id", name=op.f("pk_alert_settings")),
    )
    op.create_table(
        "alert_rules",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        _company(),
        sa.Column("rule_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("title", sa.String(80), nullable=False),
        sa.Column("unit_id", sa.Uuid(), nullable=True),
        sa.Column("amount", sa.Numeric(20, 6), nullable=True),
        sa.Column("minutes", sa.Integer(), nullable=True),
        sa.Column("roles", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("priority", sa.String(10), nullable=False),
        sa.Column("cooldown_minutes", sa.Integer(), nullable=False),
        sa.Column("ends_at", moment, nullable=True),
        sa.Column("created_at", moment, server_default=sa.text("clock_timestamp()"), nullable=False),
        sa.Column("simulated_at", moment, nullable=True),
        sa.Column("active_since", moment, nullable=True),
        sa.Column("archived_at", moment, nullable=True),
        *_checks(
            "alert_rules",
            kind_known="kind::text IN ('new_sale', 'cancelled_sale', 'high_value', 'stalled_sale')",
            title_filled="btrim(title) <> ''",
            number_positive="number > 0",
            amount_when_high="(kind = 'high_value') = (amount IS NOT NULL) AND (amount IS NULL OR amount > 0)",
            minutes_when_stalled=(
                "(kind = 'stalled_sale') = (minutes IS NOT NULL) AND (minutes IS NULL OR minutes BETWEEN 5 AND 1440)"
            ),
            roles_known=(
                "cardinality(roles) >= 1 AND cardinality(roles) <= 3"
                " AND roles <@ ARRAY['owner'::text, 'admin'::text, 'manager'::text]"
            ),
            priority_known="priority::text IN ('normal', 'high')",
            cooldown_bounded="cooldown_minutes BETWEEN 0 AND 1440",
            active_was_simulated="active_since IS NULL OR simulated_at IS NOT NULL AND archived_at IS NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_alert_rules")),
        sa.ForeignKeyConstraint(
            ["company_id", "unit_id"],
            ["units.company_id", "units.id"],
            name="fk_alert_rules_units",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("company_id", "id", name="uq_alert_rules_company"),
        sa.UniqueConstraint("company_id", "rule_id", "number", name="uq_alert_rules_number"),
    )
    op.create_index(
        "uq_alert_rules_active",
        "alert_rules",
        ["company_id", "rule_id"],
        unique=True,
        postgresql_where=sa.text("active_since IS NOT NULL"),
    )
    op.create_table(
        "alerts",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("rule_id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("sale_id", sa.Uuid(), nullable=False),
        sa.Column("unit_id", sa.Uuid(), nullable=True),
        sa.Column("occurrence", sa.BigInteger(), nullable=False),
        sa.Column("happened_at", moment, nullable=False),
        sa.Column("grouped_into", sa.Uuid(), nullable=True),
        sa.Column("held", sa.Boolean(), nullable=False),
        sa.Column("created_at", moment, nullable=False),
        sa.Column("expires_at", moment, nullable=False),
        *_checks("alerts", held_alone="NOT held OR grouped_into IS NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_alerts")),
        sa.ForeignKeyConstraint(
            ["company_id", "version_id"],
            ["alert_rules.company_id", "alert_rules.id"],
            name="fk_alerts_alert_rules",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "sale_id"],
            ["pos_orders.company_id", "pos_orders.id"],
            name="fk_alerts_pos_orders",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["grouped_into"], ["alerts.id"], name="fk_alerts_alerts", ondelete="CASCADE"),
        sa.UniqueConstraint("company_id", "id", name="uq_alerts_company"),
        sa.UniqueConstraint("rule_id", "sale_id", "occurrence", name="uq_alerts_once"),
    )
    op.create_index("ix_alerts_recent", "alerts", ["company_id", "created_at"])
    op.create_index("ix_alerts_grouped", "alerts", ["grouped_into"])
    op.create_index("ix_alerts_sale", "alerts", ["company_id", "sale_id"])
    op.create_table(
        "alert_reads",
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("alert_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("seen_at", moment, server_default=sa.text("clock_timestamp()"), nullable=False),
        sa.PrimaryKeyConstraint("alert_id", "user_id", name=op.f("pk_alert_reads")),
        sa.ForeignKeyConstraint(
            ["company_id", "alert_id"],
            ["alerts.company_id", "alerts.id"],
            name="fk_alert_reads_alerts",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name="fk_alert_reads_company_memberships",
            ondelete="RESTRICT",
        ),
    )
    _previous("0028")._allow(f"{_known()}, {_AUDITED}")
    for statement in (*_INTERNAL.values(), *_FOR_API.values(), _EVALUATE):
        op.execute(statement)
    everything = ", ".join((*_INTERNAL, *_FOR_API, "evaluate_alerts()"))
    op.execute(f"REVOKE EXECUTE ON FUNCTION {everything} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FOR_API)} TO {_API}")
    op.execute(f"GRANT EXECUTE ON FUNCTION evaluate_alerts() TO {_WORKER}")
    for table in ("alert_settings", "alert_rules", "alerts", "alert_reads"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    # Os alertas e as leituras só saem por `my_alerts`: uma consulta direta escaparia da conferência.
    for table, roles in (("alert_settings", "'owner', 'admin', 'manager'"), ("alert_rules", "'owner'")):
        op.execute(
            f"CREATE POLICY own_company ON {table} FOR SELECT TO {_API}"
            f" USING (company_id = (SELECT actor_company()) AND (SELECT actor_role()) IN ({roles}))"
        )
        op.execute(f"GRANT SELECT ON {table} TO {_API}")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION evaluate_alerts(), {', '.join(_FOR_API)}")
    op.execute("DROP FUNCTION alert_applies(alert_rules, pos_orders), alert_occurrence(alert_rules, pos_orders)")
    op.execute("DROP FUNCTION alert_moment(alert_rules, pos_orders), alert_unit(pos_orders)")
    for table in ("alert_reads", "alerts", "alert_rules", "alert_settings"):
        op.drop_table(table)
    _previous("0028")._allow(_known())
