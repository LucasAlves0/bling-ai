"""Uma sugestão só vale enquanto tudo que a sustentou ainda é verdade. Desenho em docs/OFFERS.md.

Revisão: 0038
Anterior: 0037

Correções da auditoria das entregas 6 a 9 (Issue 93):

- D9-01: `sale_waits` diz se há um aviso aceito que ninguém leu ainda. Enquanto houver, nada é sugerido, mostrado nem
  enviado. Esperar não retira a sugestão: se a leitura mostrar que nada mudou, ela volta.
- D9-02: a decisão guarda o modo em que nasceu; a regra, desde quando vale sem pausa; e a sugestão, a versão das regras
  da empresa. Mudar e voltar atrás não revive o que foi avaliado antes.
- D9-03: a prova do estoque vai junto: de quais depósitos e de quando. A sugestão não dura mais que ela.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None

_WORKER = "bling_ai_worker"

_WAITS = """
CREATE FUNCTION sale_waits(p_sale uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT o.waiting_since IS NOT NULL OR EXISTS (SELECT FROM public.bling_events e
        WHERE e.company_id = o.company_id AND e.connector = o.connector AND e.generation = o.generation
          AND e.order_ref = o.order_ref AND e.state = 'pending')
    FROM public.pos_orders o WHERE o.id = p_sale
$$
"""

_RULES_NOW = """
CREATE FUNCTION current_rules_number(p_company uuid) RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT max(b.number) FROM public.business_rules b
    WHERE b.company_id = p_company AND b.published_at IS NOT NULL AND b.ended_at IS NULL
$$
"""

_INTERNAL = {"sale_waits(uuid)": _WAITS, "current_rules_number(uuid)": _RULES_NOW}

_OLD_EMIT = (
    "emit_offer(uuid, integer, integer, uuid, uuid, uuid, uuid, numeric, jsonb, integer, timestamptz, boolean, "
    "integer, integer, integer)"
)
_NEW_EMIT = _OLD_EMIT.replace("timestamptz, boolean, integer", "timestamptz, text[], integer, boolean, integer")

_KEPT = (
    ("offer_decisions", sa.Column("mode_since", sa.DateTime(timezone=True), nullable=True)),
    ("offer_rules", sa.Column("steady_since", sa.DateTime(timezone=True), nullable=True)),
    ("offers", sa.Column("rules_number", sa.Integer(), nullable=True)),
    ("offers", sa.Column("deposits", sa.ARRAY(sa.Text()), nullable=True)),
)


def _previous(number: str):
    return context.script.get_revision(number).module


def _change(source: str, *changes: tuple[str, str]) -> str:
    return _previous("0025")._change(source, *changes)


def _replace(source: str) -> str:
    return _change(source, ("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"))


def _pause(marking: bool) -> str:
    text = _replace(_previous("0032")._PAUSE)
    change = "SET paused_at = CASE WHEN p_paused THEN clock_timestamp() END"
    return _change(text, (change, f"{change},\n            steady_since = clock_timestamp()")) if marking else text


def _ask(marking: bool) -> str:
    text = _previous("0034")._ask(timed=True)
    if not marking:
        return text
    return _change(
        text,
        ("received_at, created_at)", "received_at, created_at,\n            mode_since)"),
        ("arrived, clock_timestamp())", "arrived, clock_timestamp(), settings.since)"),
    )


def _claim(strict: bool) -> str:
    text = _replace(_previous("0033")._CLAIM)
    if not strict:
        return text
    return _change(
        text,
        ("    refused text;", "    refused text;\n    begun timestamptz;"),
        ("SELECT s.mode INTO mode FROM", "SELECT s.mode, s.since INTO mode, begun FROM"),
        (
            "THEN 'desligada'\n",
            "THEN 'desligada'\n            WHEN known.mode_since IS DISTINCT FROM begun THEN 'antes_do_modo'\n",
        ),
        (
            "sale.doubt IS NOT NULL OR sale.waiting_since IS NOT NULL;",
            "sale.doubt IS NOT NULL OR public.sale_waits(sale.id);",
        ),
    )


def _emit() -> str:
    return _change(
        _previous("0036")._emit(keeping=True),
        ("CREATE OR REPLACE FUNCTION", "CREATE FUNCTION"),
        (
            "p_stock_at timestamptz, p_live",
            "p_stock_at timestamptz, p_deposits text[], p_stock_lasts integer,\n        p_live",
        ),
        (
            "THEN 'avisos_desligados'\n",
            "THEN 'avisos_desligados'\n"
            "        WHEN known.mode_since IS DISTINCT FROM settings.since THEN 'modo_mudou'\n",
        ),
        ("OR sale.waiting_since IS NOT NULL THEN 'venda_mudou'\n", "OR public.sale_waits(sale.id) THEN 'venda_mudou'\n"
         "        WHEN sale.rules_number IS DISTINCT FROM public.current_rules_number(sale.company_id)\n"
         "            THEN 'regras_mudaram'\n"),
        (
            "OR rule.paused_at IS NOT NULL OR",
            "OR rule.paused_at IS NOT NULL OR rule.steady_since > known.claimed_at OR",
        ),
        (
            "            THEN 'regra_mudou'\n",
            "            THEN 'regra_mudou'\n"
            "        WHEN p_stock_at IS NULL OR p_stock_at <= moment - make_interval(secs => p_stock_lasts)\n"
            "            THEN 'estoque_antigo'\n"
            "        WHEN p_deposits IS DISTINCT FROM public.unit_bling_deposits(sale.company_id, sale.connector,\n"
            "            sale.generation, p_unit) OR p_deposits = '{}' THEN 'estoque_mudou'\n",
        ),
        (
            "seller_ref, available, created_at,\n                expires_at)",
            "seller_ref, available, created_at,\n                expires_at, rules_number, deposits)",
        ),
        (
            "moment + make_interval(secs => p_lasts))",
            # Quem mostra a sugestão afirma que há estoque: ela acaba junto com a prova disso.
            "least(moment + make_interval(secs => p_lasts),\n"
            "                    p_stock_at + make_interval(secs => p_stock_lasts)), sale.rules_number, p_deposits)",
        ),
    )  # fmt: skip


def _problem(strict: bool) -> str:
    text = _replace(_previous("0035")._PROBLEM)
    if not strict:
        return text
    return _change(
        text,
        (
            "AND s.mode = 'live') THEN",
            "AND s.mode = 'live'\n                        AND s.since <= known.created_at) THEN",
        ),
        (
            "    ELSIF sale.stage <> 'open' THEN\n",
            "    ELSIF known.rules_number IS DISTINCT FROM public.current_rules_number(known.company_id) THEN\n"
            "        RETURN 'regras_mudaram';\n"
            "    ELSIF public.sale_waits(sale.id) THEN\n"
            "        RETURN 'venda_em_leitura';\n"
            "    ELSIF sale.stage <> 'open' THEN\n",
        ),
        (
            "    ELSIF NOT EXISTS (SELECT FROM jsonb_array_elements(sale.items) AS i\n",
            # Sem saber que peça é aquela, ela pode ser a sugerida.
            "    ELSIF EXISTS (SELECT FROM jsonb_array_elements(sale.items) AS i WHERE i ->> 'produto' IS NULL) THEN\n"
            "        RETURN 'itens_incompletos';\n"
            "    ELSIF NOT EXISTS (SELECT FROM jsonb_array_elements(sale.items) AS i\n",
        ),
        (
            "OR rule.paused_at IS NOT NULL OR rule.archived_at IS NOT NULL\n",
            "OR rule.paused_at IS NOT NULL OR rule.archived_at IS NOT NULL\n"
            "        OR rule.steady_since > known.created_at\n",
        ),
        (
            "        RETURN 'regra_mudou';\n",
            "        RETURN 'regra_mudou';\n"
            "    ELSIF known.deposits IS DISTINCT FROM public.unit_bling_deposits(sale.company_id, sale.connector,\n"
            "        sale.generation, known.unit_id) THEN\n"
            "        RETURN 'estoque_mudou';\n",
        ),
    )  # fmt: skip


def _check(strict: bool) -> str:
    text = _replace(_previous("0035")._CHECK)
    return _change(text, ("'regra_mudou'", "'regra_mudou', 'regras_mudaram', 'estoque_mudou'")) if strict else text


def _push(strict: bool) -> str:
    text = _replace(_previous("0035")._CLAIM)
    change = "(s.waiting_since IS NULL OR o.expires_at <= moment)"
    return _change(text, (change, "(NOT public.sale_waits(s.id) OR o.expires_at <= moment)")) if strict else text


def _swap(old: str, new: str, statement: str) -> None:
    op.execute(f"DROP FUNCTION {old}")
    op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {new} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {new} TO {_WORKER}")


def _others(strict: bool) -> tuple[str, ...]:
    return tuple(change(strict) for change in (_pause, _ask, _claim, _problem, _check, _push))


def upgrade() -> None:
    for table, column in _KEPT:
        op.add_column(table, column.copy())
    # Uma regra retomada antes desta versão: a última gravação dela não foi guardada, e as sugestões abertas acabam.
    op.execute("UPDATE offer_rules SET steady_since = clock_timestamp()")
    for statement in _INTERNAL.values():
        op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join(_INTERNAL)} FROM PUBLIC")
    for statement in _others(strict=True):
        op.execute(statement)
    _swap(_OLD_EMIT, _NEW_EMIT, _emit())


def downgrade() -> None:
    before = _change(_previous("0036")._emit(keeping=True), ("CREATE OR REPLACE FUNCTION", "CREATE FUNCTION"))
    _swap(_NEW_EMIT, _OLD_EMIT, before)
    for statement in _others(strict=False):
        op.execute(statement)
    op.execute(f"DROP FUNCTION {', '.join(_INTERNAL)}")
    for table, column in reversed(_KEPT):
        op.drop_column(table, column.name)
