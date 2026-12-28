"""Que períodos a procura pelas vendas cobriu de verdade (AUD-02-03, Issue 140).

Revisão: 0058
Anterior: 0057

`pos_companies` só guardava a hora da última procura completa. Isso não diz nada sobre os dias de antes: depois de um
fim de semana parado, uma procura de um minuto fazia os sete dias parecerem completos.

- `pos_covered_spans` guarda os intervalos em que nenhuma venda pode ter passado sem ser vista. Uma procura completa vai
  do começo do primeiro dia procurado até a hora em que ela **começou**: o que entrou depois é da seguinte. Se encosta
  no intervalo anterior, ele cresce; se não, sobra um buraco, e ele continua conhecido.
- Uma procura interrompida, ou que parou antes da última página, não cobre nada.
- O intervalo é da conexão em que foi procurado. A hora e a conclusão da procura anterior são apagadas quando a de outra
  conexão começa: antes, a nova herdava a prova da antiga.
- Nada é suposto sobre o que veio antes desta migração: esse tempo aparece como não acompanhado.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0058"
down_revision = "0057"
branch_labels = None
depends_on = None

_API, _WORKER = "bling_ai_api", "bling_ai_worker"
_CLAIM = "claim_pos_listing(integer, integer)"
_LISTED = "note_listed_pos_orders(uuid, text, integer, integer, integer, boolean, jsonb)"
_COVERAGE = "pos_coverage(timestamptz)"
# A busca é por data do pedido, e no Brasil um dia começa entre 2h e 5h em UTC. A hora mais tarde não inclui um pedaço
# do dia anterior que a loja mais a oeste ainda estaria vendendo.
_DAY_BEGINS = "5 hours"

_RESET = (
    "    UPDATE public.pos_companies p SET listed_at = moment,",
    "    UPDATE public.pos_companies p SET listed_at = moment,\n"
    "            covered_at = CASE WHEN p.listing_generation = generation THEN p.covered_at END,\n"
    "            covered_whole = CASE WHEN p.listing_generation = generation THEN p.covered_whole END,",
)
_SPANNED = (
    "    UPDATE public.pos_companies p SET listing_page = coalesce(p_next, 1),",
    f"""    IF p_next IS NULL AND p_whole THEN
        SELECT (p.listing_start::timestamp AT TIME ZONE 'UTC') + interval '{_DAY_BEGINS}', p.listing_begun_at
            INTO since, upto FROM public.pos_companies p WHERE p.company_id = p_company;
        UPDATE public.pos_covered_spans s SET ended_at = greatest(s.ended_at, upto)
            WHERE s.company_id = p_company AND s.connector = p_connector AND s.generation = p_generation
              AND s.ended_at >= since;
        IF NOT FOUND THEN
            INSERT INTO public.pos_covered_spans (company_id, connector, generation, began_at, ended_at)
                VALUES (p_company, p_connector, p_generation, since, upto);
        END IF;
    END IF;
    UPDATE public.pos_companies p SET listing_page = coalesce(p_next, 1),""",  # noqa: S608 (só constantes daqui)
)
_DECLARED = ("    different integer;\n", "    different integer;\n    since timestamptz;\n    upto timestamptz;\n")

_COVERED = """
CREATE FUNCTION pos_coverage(p_since timestamptz, OUT since timestamptz, OUT covered_at timestamptz,
                             OUT covered_whole boolean, OUT began timestamptz[], OUT ended timestamptz[])
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT c.connected_at, CASE WHEN p.listing_generation = c.generation THEN p.covered_at END,
        CASE WHEN p.listing_generation = c.generation THEN p.covered_whole END, s.began, s.ended
    FROM public.bling_connections c LEFT JOIN public.pos_companies p ON p.company_id = c.company_id
    CROSS JOIN LATERAL (
        SELECT coalesce(array_agg(k.began_at ORDER BY k.began_at), '{}') AS began,
            coalesce(array_agg(k.ended_at ORDER BY k.began_at), '{}') AS ended
        FROM public.pos_covered_spans k WHERE k.company_id = c.company_id AND k.connector = c.connector
            AND k.generation = c.generation AND k.ended_at > p_since) s
    WHERE c.company_id = public.actor_company() AND c.status = 'active'
    ORDER BY c.connected_at DESC LIMIT 1
$$
"""


def _previous(number: str):
    return context.script.get_revision(number).module


def _alter(name: str, *changes: tuple[str, str]) -> None:
    """Só o corpo muda: as permissões e quem depende da função continuam."""
    tools = _previous("0057")
    op.execute(
        tools._change(tools._current(name), *changes).replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
    )


def _publish(name: str, statement: str) -> None:
    op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {name} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {name} TO {_API}")


def upgrade() -> None:
    moment = _previous("0023")._moment
    op.create_table(
        "pos_covered_spans",
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("connector", sa.String(20), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        moment("began_at", nullable=False),
        moment("ended_at", nullable=False),
        sa.CheckConstraint("ended_at > began_at", name=op.f("ck_pos_covered_spans_forward")),
        sa.ForeignKeyConstraint(
            ["company_id", "connector"],
            ["bling_connections.company_id", "bling_connections.connector"],
            name=op.f("fk_pos_covered_spans_bling_connections"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("company_id", "connector", "generation", "began_at", name=op.f("pk_pos_covered_spans")),
    )
    # Só as funções daqui a alcançam: nenhum papel recebe permissão, e sem uma regra ninguém vê uma linha.
    op.execute("ALTER TABLE pos_covered_spans ENABLE ROW LEVEL SECURITY")
    _alter(_CLAIM, _RESET)
    _alter(_LISTED, _DECLARED, _SPANNED)
    op.execute("DROP FUNCTION pos_coverage()")
    _publish(_COVERAGE, _COVERED)


def downgrade() -> None:
    op.execute(f"DROP FUNCTION {_COVERAGE}")
    _publish("pos_coverage()", _previous("0049")._COVERAGE)
    _alter(_LISTED, *((new, old) for old, new in (_SPANNED, _DECLARED)))
    _alter(_CLAIM, tuple(reversed(_RESET)))
    op.drop_table("pos_covered_spans")
