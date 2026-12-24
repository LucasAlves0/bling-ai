"""Vínculos entre o Teseu e o Bling, e computadores autorizados. Desenho em docs/LINKS.md.

Revisão: 0023
Anterior: 0022

- `bling_store_links`: qual loja do Bling é qual unidade.
- `bling_person_links`: qual vendedor ou operador do Bling é qual pessoa.
- `computers`: em qual computador uma pessoa atua, e em qual unidade ele fica.

Os códigos do Bling são textos opacos: nada é deduzido de nome, e-mail ou posição. Cada vínculo guarda a geração da
conexão em que foi confirmado. Se a empresa conectar de novo e a conta não for provada, ele deixa de valer até alguém
confirmar outra vez, porque o mesmo código em outra conta é outra loja.

A API só grava por funções. As leituras de gerentes e vendedores são limitadas também pelo banco, por unidade (DT-32).
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None

_API, _WORKER = "bling_ai_api", "bling_ai_worker"
_CONNECTORS = "'bling_mcp', 'bling_rest'"
_AUDITED = (
    "'store_link.confirmed', 'store_link.removed', 'person_link.confirmed', 'person_link.removed', "
    "'computer.authorized', 'computer.removed'"
)
_LIMITS = "p_idle integer, p_seller_idle integer"

# --- regras, sem acesso para a API --------------------------------------------------------------

_MANAGES = """
CREATE FUNCTION actor_manages(p_user uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT EXISTS (
        SELECT FROM public.company_memberships m
        WHERE m.company_id = public.actor_company() AND m.user_id = p_user AND m.deactivated_at IS NULL
          AND (public.actor_role() = 'owner'
               OR (public.actor_role() = 'admin' AND m.role::text IN ('manager', 'seller'))))
$$
"""

# A empresa inteira para quem a administra; para os outros, só onde atuam agora. As regras de leitura a usam.
_REACHES = """
CREATE FUNCTION actor_reaches_unit(p_unit uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT CASE WHEN public.actor_role() IN ('owner', 'admin')
        THEN EXISTS (SELECT FROM public.units n WHERE n.id = p_unit AND n.company_id = public.actor_company())
        ELSE EXISTS (
            SELECT FROM public.unit_memberships l JOIN public.units n ON n.id = l.unit_id
            WHERE l.unit_id = p_unit AND l.company_id = public.actor_company()
              AND l.user_id = nullif(current_setting('app.user_id', true), '')::uuid
              AND l.deactivated_at IS NULL AND n.deactivated_at IS NULL)
        END
$$
"""

# Quem administra a empresa atua em qualquer unidade ativa; os outros, só nas próprias. Tudo conferido agora.
_WORKS = """
CREATE FUNCTION works_at_unit(p_company uuid, p_user uuid, p_unit uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT EXISTS (
        SELECT FROM public.company_memberships m
            JOIN public.users u ON u.id = m.user_id
            JOIN public.units n ON n.company_id = m.company_id
        WHERE m.company_id = p_company AND m.user_id = p_user AND n.id = p_unit
          AND m.deactivated_at IS NULL AND u.deactivated_at IS NULL AND n.deactivated_at IS NULL
          AND (m.role::text IN ('owner', 'admin') OR EXISTS (
              SELECT FROM public.unit_memberships l
              WHERE l.company_id = p_company AND l.user_id = p_user AND l.unit_id = p_unit
                AND l.deactivated_at IS NULL)))
$$
"""

# O que foi confirmado vale nesta conexão? A mesma geração, ou a mesma conta, se ela for provada.
_IN_FORCE = """
CREATE FUNCTION bling_link_holds(p_company uuid, p_connector text, p_generation integer, p_account text)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT EXISTS (
        SELECT FROM public.bling_connections c
        WHERE c.company_id = p_company AND c.connector = p_connector AND c.status = 'active'
          AND (c.generation = p_generation OR (p_account IS NOT NULL AND c.account_id = p_account)))
$$
"""

# O fim de um acesso encerra o que dependia dele, na mesma transação. Reativar não traz nada de volta.
_CLOSE = """
CREATE FUNCTION close_links() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    moment timestamptz := clock_timestamp();
BEGIN
    IF TG_TABLE_NAME = 'units' THEN
        UPDATE public.bling_store_links k SET ended_at = moment, end_reason = 'unit_closed'
            WHERE k.company_id = NEW.company_id AND k.unit_id = NEW.id AND k.ended_at IS NULL;
        UPDATE public.computers c SET ended_at = moment, end_reason = 'unit_closed'
            WHERE c.company_id = NEW.company_id AND c.unit_id = NEW.id AND c.ended_at IS NULL;
    ELSIF TG_TABLE_NAME = 'unit_memberships' THEN
        UPDATE public.computers c SET ended_at = moment, end_reason = 'access_ended'
            WHERE c.company_id = NEW.company_id AND c.user_id = NEW.user_id AND c.unit_id = NEW.unit_id
              AND c.ended_at IS NULL;
    ELSE
        UPDATE public.bling_person_links k SET ended_at = moment, end_reason = 'access_ended'
            WHERE k.company_id = NEW.company_id AND k.user_id = NEW.user_id AND k.ended_at IS NULL;
        UPDATE public.computers c SET ended_at = moment, end_reason = 'access_ended'
            WHERE c.company_id = NEW.company_id AND c.user_id = NEW.user_id AND c.ended_at IS NULL;
    END IF;
    RETURN NULL;
END $$
"""
_CLOSED_BY = "units", "unit_memberships", "company_memberships"

# --- API: vínculos ------------------------------------------------------------------------------

# `p_generation` é a que a tela mostrava: quem confirma um código viu a conta daquela conexão.
_LINK_STORE = """
CREATE FUNCTION link_bling_store(p_connector text, p_generation integer, p_external text, p_unit uuid,
                                 p_new uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    person uuid := nullif(current_setting('app.user_id', true), '')::uuid;
    conn public.bling_connections;
    known public.bling_store_links;
BEGIN
    IF public.actor_role() IS DISTINCT FROM 'owner' THEN
        RAISE EXCEPTION 'Pessoa fora do alcance.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    PERFORM FROM public.companies c WHERE c.id = company FOR NO KEY UPDATE;
    SELECT * INTO conn FROM public.bling_connections c
        WHERE c.company_id = company AND c.connector = p_connector FOR SHARE;
    IF conn.id IS NULL OR conn.status <> 'active' OR conn.generation <> p_generation THEN
        RETURN 'changed';
    ELSIF NOT EXISTS (SELECT FROM public.units n
                      WHERE n.id = p_unit AND n.company_id = company AND n.deactivated_at IS NULL) THEN
        RETURN 'no_unit';
    END IF;
    SELECT * INTO known FROM public.bling_store_links k
        WHERE k.company_id = company AND k.connector = p_connector AND k.external_id = p_external
          AND k.ended_at IS NULL FOR UPDATE;
    IF known.id IS NOT NULL AND known.unit_id <> p_unit THEN
        RETURN 'taken';
    ELSIF known.id IS NOT NULL THEN
        UPDATE public.bling_store_links k SET generation = conn.generation, account_id = conn.account_id,
                confirmed_by = person, confirmed_at = clock_timestamp() WHERE k.id = known.id;
    ELSE
        INSERT INTO public.bling_store_links
            (id, company_id, connector, external_id, unit_id, generation, account_id, confirmed_by, confirmed_at)
            VALUES (p_new, company, p_connector, p_external, p_unit, conn.generation, conn.account_id, person,
                    clock_timestamp());
    END IF;
    RETURN 'confirmed';
END $$
"""

_LINK_PERSON = """
CREATE FUNCTION link_bling_person(p_connector text, p_generation integer, p_kind text, p_external text, p_user uuid,
                                  p_new uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    person uuid := nullif(current_setting('app.user_id', true), '')::uuid;
    conn public.bling_connections;
    known public.bling_person_links;
BEGIN
    IF NOT public.actor_manages(p_user) THEN
        RAISE EXCEPTION 'Pessoa fora do alcance.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    PERFORM FROM public.companies c WHERE c.id = company FOR NO KEY UPDATE;
    SELECT * INTO conn FROM public.bling_connections c
        WHERE c.company_id = company AND c.connector = p_connector FOR SHARE;
    IF conn.id IS NULL OR conn.status <> 'active' OR conn.generation <> p_generation THEN
        RETURN 'changed';
    END IF;
    SELECT * INTO known FROM public.bling_person_links k
        WHERE k.company_id = company AND k.connector = p_connector AND k.kind = p_kind AND k.external_id = p_external
          AND k.ended_at IS NULL FOR UPDATE;
    IF known.id IS NOT NULL AND known.user_id <> p_user THEN
        RETURN 'taken';
    ELSIF known.id IS NOT NULL THEN
        UPDATE public.bling_person_links k SET generation = conn.generation, account_id = conn.account_id,
                confirmed_by = person, confirmed_at = clock_timestamp() WHERE k.id = known.id;
    ELSE
        INSERT INTO public.bling_person_links
            (id, company_id, connector, kind, external_id, user_id, generation, account_id, confirmed_by, confirmed_at)
            VALUES (p_new, company, p_connector, p_kind, p_external, p_user, conn.generation, conn.account_id, person,
                    clock_timestamp());
    END IF;
    RETURN 'confirmed';
END $$
"""

_UNLINK_STORE = """
CREATE FUNCTION unlink_bling_store(p_link uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    IF public.actor_role() IS DISTINCT FROM 'owner' THEN
        RAISE EXCEPTION 'Pessoa fora do alcance.' USING ERRCODE = 'insufficient_privilege';
    END IF;
    UPDATE public.bling_store_links k SET ended_at = clock_timestamp(), end_reason = 'removed'
        WHERE k.id = p_link AND k.company_id = public.actor_company() AND k.ended_at IS NULL;
    RETURN FOUND;
END $$
"""

_UNLINK_PERSON = """
CREATE FUNCTION unlink_bling_person(p_link uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    UPDATE public.bling_person_links k SET ended_at = clock_timestamp(), end_reason = 'removed'
        WHERE k.id = p_link AND k.company_id = public.actor_company() AND k.ended_at IS NULL
          AND public.actor_manages(k.user_id);
    RETURN FOUND;
END $$
"""

# --- API: computadores --------------------------------------------------------------------------

# A pessoa pede, no próprio computador e já dentro. O código do computador fica só no cookie dele; aqui, o hash.
# Pedir não dá nada: quem administra compara o número de conferência e escolhe a unidade.
_REQUEST = f"""
CREATE FUNCTION request_computer(p_session bytea, p_token bytea, p_label text, p_check text, p_minutes integer,
                                 {_LIMITS}, OUT step text, OUT computer uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
BEGIN
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_session;
    PERFORM FROM public.users u WHERE u.id = known.user_id FOR SHARE;
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_session FOR SHARE;
    step := public.session_step(known, p_idle, p_seller_idle);
    IF step <> 'ready' THEN
        step := CASE step WHEN 'idle' THEN 'expired' ELSE step END;
        RETURN;
    END IF;
    -- Um pedido por pessoa: dois pedidos ao mesmo tempo esperam a vez aqui.
    PERFORM FROM public.company_memberships m
        WHERE m.company_id = known.company_id AND m.user_id = known.user_id FOR NO KEY UPDATE;
    UPDATE public.computers c SET ended_at = clock_timestamp(), end_reason = 'replaced'
        WHERE c.company_id = known.company_id AND c.user_id = known.user_id AND c.approved_at IS NULL
          AND c.ended_at IS NULL;
    INSERT INTO public.computers AS c
        (company_id, user_id, token_hash, label, check_code, requested_at, expires_at, session_id, seen_at)
        VALUES (known.company_id, known.user_id, p_token, p_label, p_check, clock_timestamp(),
                clock_timestamp() + make_interval(mins => p_minutes), known.id, clock_timestamp())
        RETURNING c.id INTO computer;
END $$
"""  # noqa: S608 (só constantes daqui)

_APPROVE = """
CREATE FUNCTION authorize_computer(p_computer uuid, p_unit uuid, p_days integer) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    company uuid := public.actor_company();
    person uuid := nullif(current_setting('app.user_id', true), '')::uuid;
    known public.computers;
BEGIN
    PERFORM FROM public.companies c WHERE c.id = company FOR NO KEY UPDATE;
    SELECT * INTO known FROM public.computers c WHERE c.id = p_computer AND c.company_id = company FOR UPDATE;
    IF known.id IS NULL OR NOT public.actor_manages(known.user_id) THEN
        RAISE EXCEPTION 'Computador fora do alcance.' USING ERRCODE = 'insufficient_privilege';
    ELSIF known.ended_at IS NOT NULL OR known.approved_at IS NOT NULL OR known.expires_at <= clock_timestamp() THEN
        RETURN 'changed';
    ELSIF NOT public.works_at_unit(company, known.user_id, p_unit) THEN
        RETURN 'no_unit';
    END IF;
    UPDATE public.computers c SET unit_id = p_unit, approved_by = person, approved_at = clock_timestamp(),
            expires_at = clock_timestamp() + make_interval(days => p_days) WHERE c.id = known.id;
    RETURN 'authorized';
END $$
"""

# A própria pessoa também pode retirar o dela.
_REMOVE = """
CREATE FUNCTION remove_computer(p_computer uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    UPDATE public.computers c SET ended_at = clock_timestamp(), end_reason = 'removed'
        WHERE c.id = p_computer AND c.company_id = public.actor_company() AND c.ended_at IS NULL
          AND (c.user_id = nullif(current_setting('app.user_id', true), '')::uuid
               OR public.actor_manages(c.user_id));
    RETURN FOUND;
END $$
"""

# O computador se apresenta com a sessão da pessoa. Se for de outra pessoa ou empresa, a resposta é a de um
# computador desconhecido, e nada dele é mostrado.
_PRESENT = f"""
CREATE FUNCTION present_computer(p_session bytea, p_token bytea, {_LIMITS}, OUT step text, OUT computer uuid,
                                 OUT situation text, OUT label text, OUT check_code text, OUT unit text,
                                 OUT expires_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    known public.sessions;
    found public.computers;
BEGIN
    SELECT * INTO known FROM public.sessions s WHERE s.token_hash = p_session;
    step := public.session_step(known, p_idle, p_seller_idle);
    IF step <> 'ready' THEN
        step := CASE step WHEN 'idle' THEN 'expired' ELSE step END;
        RETURN;
    END IF;
    situation := 'unknown';
    UPDATE public.computers c SET session_id = known.id, seen_at = clock_timestamp()
        WHERE c.token_hash = p_token AND c.company_id = known.company_id AND c.user_id = known.user_id
          AND c.ended_at IS NULL AND c.expires_at > clock_timestamp() RETURNING * INTO found;
    IF found.id IS NULL THEN
        RETURN;
    END IF;
    computer := found.id;
    situation := CASE WHEN found.approved_at IS NULL THEN 'pending' ELSE 'authorized' END;
    label := found.label;
    check_code := CASE WHEN found.approved_at IS NULL THEN found.check_code END;
    unit := (SELECT n.name FROM public.units n WHERE n.id = found.unit_id);
    expires_at := found.expires_at;
END $$
"""  # noqa: S608 (só constantes daqui)

# --- Worker: para onde vai um aviso (entregas 8 e 9) --------------------------------------------

# Um só destino, ou nenhum. Nunca escolhe entre dois, nem procura outro caminho quando falta um vínculo.
_RESOLVE = f"""
CREATE FUNCTION resolve_bling_destination(p_company uuid, p_connector text, p_store text, p_seller text,
                                          p_operator text, {_LIMITS}, OUT outcome text, OUT user_id uuid,
                                          OUT unit_id uuid, OUT computer uuid)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    store public.bling_store_links;
    asked integer := num_nonnulls(p_seller, p_operator);
    people uuid[];
    places uuid[];
    valid boolean;
BEGIN
    IF NOT EXISTS (
        SELECT FROM public.bling_connections c JOIN public.companies o ON o.id = c.company_id
        WHERE c.company_id = p_company AND c.connector = p_connector AND c.status = 'active'
          AND o.deactivated_at IS NULL) THEN
        outcome := 'no_connection';
        RETURN;
    END IF;
    SELECT * INTO store FROM public.bling_store_links k
        WHERE k.company_id = p_company AND k.connector = p_connector AND k.external_id = p_store
          AND k.ended_at IS NULL;
    IF store.id IS NULL THEN
        outcome := 'unknown_store';
        RETURN;
    END IF;
    SELECT array_agg(k.user_id), bool_and(public.bling_link_holds(p_company, p_connector, k.generation, k.account_id))
        INTO people, valid FROM public.bling_person_links k
        WHERE k.company_id = p_company AND k.connector = p_connector AND k.ended_at IS NULL
          AND ((k.kind = 'seller' AND k.external_id = p_seller)
               OR (k.kind = 'operator' AND k.external_id = p_operator));
    IF asked = 0 OR coalesce(cardinality(people), 0) < asked THEN
        outcome := 'unknown_person';
        RETURN;
    ELSIF NOT valid OR NOT public.bling_link_holds(p_company, p_connector, store.generation, store.account_id) THEN
        outcome := 'confirm_again';
        RETURN;
    ELSIF (SELECT count(DISTINCT p) FROM unnest(people) AS p) > 1 THEN
        outcome := 'many_people';
        RETURN;
    ELSIF NOT public.works_at_unit(p_company, people[1], store.unit_id) THEN
        outcome := 'out_of_unit';
        RETURN;
    END IF;
    SELECT array_agg(c.id) INTO places FROM public.computers c JOIN public.sessions s ON s.id = c.session_id
        WHERE c.company_id = p_company AND c.user_id = people[1] AND c.unit_id = store.unit_id
          AND c.approved_at IS NOT NULL AND c.ended_at IS NULL AND c.expires_at > clock_timestamp()
          AND s.user_id = c.user_id AND s.company_id = c.company_id
          AND public.session_step(s, p_idle, p_seller_idle) = 'ready';
    IF coalesce(cardinality(places), 0) <> 1 THEN
        outcome := CASE WHEN places IS NULL THEN 'no_computer' ELSE 'many_computers' END;
        RETURN;
    END IF;
    outcome := 'found';
    user_id := people[1];
    unit_id := store.unit_id;
    computer := places[1];
END $$
"""  # noqa: S608 (só constantes daqui)

_INTERNAL = {
    "close_links()": _CLOSE,
    "works_at_unit(uuid, uuid, uuid)": _WORKS,
    "bling_link_holds(uuid, text, integer, text)": _IN_FORCE,
}
_FOR_API = {
    "actor_manages(uuid)": _MANAGES,
    "actor_reaches_unit(uuid)": _REACHES,
    "link_bling_store(text, integer, text, uuid, uuid)": _LINK_STORE,
    "link_bling_person(text, integer, text, text, uuid, uuid)": _LINK_PERSON,
    "unlink_bling_store(uuid)": _UNLINK_STORE,
    "unlink_bling_person(uuid)": _UNLINK_PERSON,
    "request_computer(bytea, bytea, text, text, integer, integer, integer)": _REQUEST,
    "authorize_computer(uuid, uuid, integer)": _APPROVE,
    "remove_computer(uuid)": _REMOVE,
    "present_computer(bytea, bytea, integer, integer)": _PRESENT,
}
_FOR_WORKER = {"resolve_bling_destination(uuid, text, text, text, text, integer, integer)": _RESOLVE}

_IN_COMPANY = "company_id = (SELECT actor_company())"
_ADMINISTERS = "(SELECT actor_role()) IN ('owner', 'admin')"
_OWN = "user_id = nullif(current_setting('app.user_id', true), '')::uuid"
_POLICIES = {
    "bling_store_links": f"{_IN_COMPANY} AND actor_reaches_unit(unit_id)",
    "bling_person_links": f"{_IN_COMPANY} AND ({_ADMINISTERS} OR {_OWN})",
    "computers": f"{_IN_COMPANY} AND ({_ADMINISTERS} OR {_OWN})",
}
# Sem o hash do computador nem a sessão dele: nenhuma tela precisa.
_READABLE = (
    "id, company_id, user_id, unit_id, label, check_code, requested_at, approved_by, approved_at, expires_at, "
    "seen_at, ended_at, end_reason"
)


def _previous(number: str):
    return context.script.get_revision(number).module


def _known() -> str:
    connections = _previous("0022")
    return f"{connections._known()}, {connections._AUDITED}"


def _allow(actions: str) -> None:
    _previous("0016")._check("ck_audit_events_action_known", "audit_events", f"action::text IN ({actions})")


def _moment(name: str, **options: object) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), **options)


def _member_key(table: str, column: str, name: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["company_id", column],
        ["company_memberships.company_id", "company_memberships.user_id"],
        name=op.f(f"fk_{table}_{name}"),
        ondelete="RESTRICT",
    )


def _unit_key(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["company_id", "unit_id"], ["units.company_id", "units.id"], name=op.f(f"fk_{table}_units"), ondelete="RESTRICT"
    )


def _create_links(table: str, *columns: sa.Column, rules: tuple, unique: list[str], reasons: str) -> None:
    op.create_table(
        table,
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("connector", sa.String(length=20), nullable=False),
        sa.Column("external_id", sa.String(length=64), nullable=False),
        *columns,
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("account_id", sa.String(length=200), nullable=True),
        sa.Column("confirmed_by", sa.Uuid(), nullable=False),
        _moment("confirmed_at", nullable=False),
        _moment("ended_at", nullable=True),
        sa.Column("end_reason", sa.String(length=20), nullable=True),
        sa.CheckConstraint(f"connector::text IN ({_CONNECTORS})", name=op.f(f"ck_{table}_connector_known")),
        sa.CheckConstraint("external_id ~ '^[!-~]+$'", name=op.f(f"ck_{table}_external_plain")),
        sa.CheckConstraint("(ended_at IS NULL) = (end_reason IS NULL)", name=op.f(f"ck_{table}_ended_with_reason")),
        sa.CheckConstraint(f"end_reason::text IN ({reasons})", name=op.f(f"ck_{table}_end_reason_known")),
        *rules,
        sa.ForeignKeyConstraint(
            ["company_id", "connector"],
            ["bling_connections.company_id", "bling_connections.connector"],
            name=op.f(f"fk_{table}_bling_connections"),
            ondelete="RESTRICT",
        ),
        _member_key(table, "confirmed_by", "confirmed_by"),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{table}")),
    )
    op.create_index(f"uq_{table}_open", table, unique, unique=True, postgresql_where=sa.text("ended_at IS NULL"))


def upgrade() -> None:
    _create_links(
        "bling_store_links",
        sa.Column("unit_id", sa.Uuid(), nullable=False),
        rules=(_unit_key("bling_store_links"),),
        unique=["company_id", "connector", "external_id"],
        reasons="'removed', 'unit_closed'",
    )
    _create_links(
        "bling_person_links",
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        rules=(
            sa.CheckConstraint("kind::text IN ('seller', 'operator')", name=op.f("ck_bling_person_links_kind_known")),
            _member_key("bling_person_links", "user_id", "company_memberships"),
        ),
        unique=["company_id", "connector", "kind", "external_id"],
        reasons="'removed', 'access_ended'",
    )
    op.create_table(
        "computers",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("unit_id", sa.Uuid(), nullable=True),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        sa.Column("label", sa.String(length=40), nullable=False),
        sa.Column("check_code", sa.String(length=6), nullable=False),
        _moment("requested_at", nullable=False),
        sa.Column("approved_by", sa.Uuid(), nullable=True),
        _moment("approved_at", nullable=True),
        _moment("expires_at", nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),  # sem chave estrangeira: as sessões são temporárias
        _moment("seen_at", nullable=False),
        _moment("ended_at", nullable=True),
        sa.Column("end_reason", sa.String(length=20), nullable=True),
        sa.CheckConstraint("octet_length(token_hash) = 32", name=op.f("ck_computers_token_is_hashed")),
        sa.CheckConstraint("btrim(label) <> '' AND btrim(label) = label", name=op.f("ck_computers_label_filled")),
        sa.CheckConstraint("check_code ~ '^[0-9]{6}$'", name=op.f("ck_computers_check_code_digits")),
        sa.CheckConstraint(
            "num_nonnulls(unit_id, approved_by, approved_at) IN (0, 3)", name=op.f("ck_computers_approved_whole")
        ),
        sa.CheckConstraint("(ended_at IS NULL) = (end_reason IS NULL)", name=op.f("ck_computers_ended_with_reason")),
        sa.CheckConstraint(
            "end_reason::text IN ('removed', 'replaced', 'access_ended', 'unit_closed')",
            name=op.f("ck_computers_end_reason_known"),
        ),
        _unit_key("computers"),
        _member_key("computers", "user_id", "company_memberships"),
        _member_key("computers", "approved_by", "approved_by"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_computers")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_computers_token_hash")),
    )
    op.create_index(
        "uq_computers_pending",
        "computers",
        ["company_id", "user_id"],
        unique=True,
        postgresql_where=sa.text("approved_at IS NULL AND ended_at IS NULL"),
    )
    _allow(f"{_known()}, {_AUDITED}")
    for statement in (*_INTERNAL.values(), *_FOR_API.values(), *_FOR_WORKER.values()):
        op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join((*_INTERNAL, *_FOR_API, *_FOR_WORKER))} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FOR_API)} TO {_API}")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(_FOR_WORKER)} TO {_WORKER}")
    for table, condition in _POLICIES.items():
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY within_reach ON {table} FOR SELECT TO {_API} USING ({condition})")
        columns = f" ({_READABLE})" if table == "computers" else ""
        op.execute(f"GRANT SELECT{columns} ON {table} TO {_API}")
    for table in _CLOSED_BY:
        op.execute(
            f"CREATE TRIGGER close_links AFTER UPDATE OF deactivated_at ON {table} FOR EACH ROW "
            "WHEN (NEW.deactivated_at IS NOT NULL AND OLD.deactivated_at IS NULL) EXECUTE FUNCTION close_links()"
        )


def downgrade() -> None:
    # Os vínculos se perdem e são confirmados de novo. A trilha não: depois do primeiro registro, o banco recusa.
    for table in _CLOSED_BY:
        op.execute(f"DROP TRIGGER close_links ON {table}")
    for table in _POLICIES:
        op.drop_table(table)
    op.execute(f"DROP FUNCTION {', '.join((*_INTERNAL, *_FOR_API, *_FOR_WORKER))}")
    _allow(_known())
