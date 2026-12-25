"""O que o painel precisa saber: desde quando as vendas são acompanhadas, e de quem é cada sugestão.

Revisão: 0049
Anterior: 0048

- `pos_coverage`: desde quando a conexão atual existe e quando a procura pelas vendas do dia terminou. Só datas.
- `offer_results` ganha a unidade e a pessoa de cada sugestão, no fim da linha. Quem alcança o quê não muda.
"""

from alembic import context, op

revision = "0049"
down_revision = "0048"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_RESULTS = "offer_results(timestamptz, integer)"
_COVERAGE = """
CREATE FUNCTION pos_coverage(OUT since timestamptz, OUT covered_at timestamptz, OUT covered_whole boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT c.connected_at, CASE WHEN p.listing_generation = c.generation THEN p.covered_at END,
        CASE WHEN p.listing_generation = c.generation THEN p.covered_whole END
    FROM public.bling_connections c LEFT JOIN public.pos_companies p ON p.company_id = c.company_id
    WHERE c.company_id = public.actor_company() AND c.status = 'active'
    ORDER BY c.connected_at DESC LIMIT 1
$$
"""


def _previous(number: str):
    return context.script.get_revision(number).module


def _named() -> str:
    before = _previous("0040")
    return before._change(
        before._results(),
        ("moved boolean, complete boolean)", "moved boolean, complete boolean,\n    unit_id uuid, person_id uuid)"),
        (
            "               OR i ->> 'produto' = v.offer_product AND i ->> 'quantidade' IS NULL)\n",
            "               OR i ->> 'produto' = v.offer_product AND i ->> 'quantidade' IS NULL),\n"
            "        o.unit_id, o.user_id\n",
        ),
    )


def _publish(name: str, statement: str) -> None:
    op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {name} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {name} TO {_API}")


def upgrade() -> None:
    op.execute(f"DROP FUNCTION {_RESULTS}")
    _publish(_RESULTS, _named())
    _publish("pos_coverage()", _COVERAGE)


def downgrade() -> None:
    op.execute("DROP FUNCTION pos_coverage()")
    op.execute(f"DROP FUNCTION {_RESULTS}")
    _publish(_RESULTS, _previous("0040")._results())
