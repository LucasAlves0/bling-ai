"""De quem é um resultado, e o que veio antes do quê. Desenho em docs/OFFERS.md.

Revisão: 0040
Anterior: 0039

Correções da auditoria das entregas 6 a 9 (Issue 96):

- D9-05: a sugestão guarda a loja em que nasceu. Se a venda foi para outra, ou a loja para outra unidade, o resultado
  diz só isso: a situação atual é assunto da outra unidade. E só responde quem a recebeu, no mesmo computador.
- D9-06: "depois da sugestão" passa a exigir que alguém já a tivesse visto. Uma resposta dada quando a venda já tinha
  andado é guardada, sem virar uma visão. Uma peça sem código ou um aviso por ler não provam uma ausência.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_NAME = "offer_results(timestamptz, integer)"

# A venda saiu da unidade em que a sugestão nasceu. Um vínculo encerrado sem outro no lugar não conta: a empresa pode
# só ter conectado de novo.
_MOVED = """
CREATE FUNCTION offer_moved(p_offer uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT o.store_ref IS DISTINCT FROM s.store_ref OR EXISTS (SELECT FROM public.bling_store_links k
        WHERE k.company_id = s.company_id AND k.connector = s.connector AND k.external_id = s.store_ref
          AND k.ended_at IS NULL AND k.unit_id <> o.unit_id)
    FROM public.offers o JOIN public.pos_orders s ON s.id = o.sale_id WHERE o.id = p_offer
$$
"""


def _previous(number: str):
    return context.script.get_revision(number).module


def _change(source: str, *changes: tuple[str, str]) -> str:
    return _previous("0025")._change(source, *changes)


def _replace(source: str) -> str:
    return _change(source, ("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"))


def _emit(placing: bool) -> str:
    text = _replace(_previous("0038")._emit())
    if not placing:
        return text
    return _change(
        text,
        ("expires_at, rules_number, deposits)", "expires_at, rules_number, deposits, store_ref)"),
        ("sale.rules_number, p_deposits)", "sale.rules_number, p_deposits, sale.store_ref)"),
    )


def _note(strict: bool) -> str:
    text = _replace(_previous("0036")._NOTE)
    if not strict:
        return text
    return _change(
        text,
        (
            "WHEN last_at <= coalesce(o.seen_at, o.created_at) THEN 'before'\n",
            # Sem chegar à página, ninguém a viu. Entre chegar e ser vista, não se sabe.
            "WHEN last_at <= coalesce(o.delivered_at, 'infinity') THEN 'before'\n",
        ),
        ("WHEN first_at > coalesce(o.seen_at, o.created_at) THEN", "WHEN first_at > o.seen_at THEN"),
    )


def _seen(strict: bool) -> str:
    text = _replace(_previous("0035")._SEEN)
    if not strict:
        return text
    return _change(
        text,
        (
            "AND o.expires_at > clock_timestamp();\n",
            "AND o.expires_at > clock_timestamp()\n"
            # A chave do servidor já decidiu o que chegou à página. Uma venda sendo lida de novo ainda foi vista.
            "          AND coalesce(public.offer_problem(o.id, true, p_idle, p_seller_idle), 'venda_em_leitura')\n"
            "              IN ('venda_em_leitura', 'venda_com_duvida');\n",
        ),
    )


def _answer(strict: bool) -> str:
    text = _replace(_previous("0036")._ANSWER)
    if not strict:
        return text
    return _change(
        text,
        ("AND who.computer IS NOT NULL", "AND o.computer_id = who.computer"),
        (
            "SET seen_at = coalesce(o.seen_at, moment),",
            "SET seen_at = coalesce(o.seen_at, (SELECT moment FROM public.pos_orders s\n"
            "            JOIN public.offer_rule_versions v ON v.id = o.version_id WHERE s.id = o.sale_id\n"
            "              AND s.stage = 'open' AND s.doubt IS NULL AND NOT public.sale_waits(s.id)\n"
            "              AND NOT public.sale_has_item(s.items, v.offer_product))),\n       ",
        ),
    )


def _recent(strict: bool) -> str:
    text = _replace(_previous("0036")._RECENT)
    return _change(text, ("AND who.computer IS NOT NULL", "AND o.computer_id = who.computer")) if strict else text


def _results() -> str:
    return _change(
        _previous("0036")._RESULTS,
        ("added_when text, present boolean)", "added_when text, present boolean, moved boolean, complete boolean)"),
        ("        s.stage, s.doubt IS NOT NULL,\n", "        CASE WHEN NOT m.moved THEN s.stage END,\n"
         "        CASE WHEN NOT m.moved THEN s.doubt IS NOT NULL OR public.sale_waits(s.id) END,\n"),
        (
            "        EXISTS (SELECT FROM public.bling_connections c",
            "        NOT m.moved AND EXISTS (SELECT FROM public.bling_connections c",
        ),
        (
            "        o.seller_ref IS NOT DISTINCT FROM s.seller_ref, o.added_when,\n"
            "        public.sale_has_item(s.items, v.offer_product)\n",
            "        CASE WHEN NOT m.moved THEN o.seller_ref IS NOT DISTINCT FROM s.seller_ref END,\n"
            "        CASE WHEN NOT m.moved THEN o.added_when END,\n"
            "        CASE WHEN NOT m.moved THEN public.sale_has_item(s.items, v.offer_product) END, m.moved,\n"
            "        s.items <> '[]' AND NOT EXISTS (SELECT FROM jsonb_array_elements(s.items) AS i\n"
            "            WHERE i ->> 'produto' IS NULL\n"
            "               OR i ->> 'produto' = v.offer_product AND i ->> 'quantidade' IS NULL)\n",
        ),
        (
            "    JOIN public.users p ON p.id = o.user_id\n",
            "    JOIN public.users p ON p.id = o.user_id\n"
            "    CROSS JOIN LATERAL (SELECT public.offer_moved(o.id) AS moved) m\n",
        ),
    )  # fmt: skip


def _swap(statement: str) -> None:
    op.execute(f"DROP FUNCTION {_NAME}")
    op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {_NAME} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_NAME} TO {_API}")


def upgrade() -> None:
    op.add_column("offers", sa.Column("store_ref", sa.String(length=64), nullable=True))
    # Só quando a venda não mudou desde a sugestão se sabe em que loja ela nasceu. As outras ficam sem afirmação.
    op.execute(
        "UPDATE offers o SET store_ref = s.store_ref FROM pos_orders s "
        "WHERE s.id = o.sale_id AND s.revision = o.sale_revision"
    )
    op.execute(_MOVED)
    op.execute("REVOKE EXECUTE ON FUNCTION offer_moved(uuid) FROM PUBLIC")
    for change in (_emit, _note, _seen, _answer, _recent):
        op.execute(change(True))
    _swap(_results())


def downgrade() -> None:
    _swap(_previous("0036")._RESULTS)
    for change in (_emit, _note, _seen, _answer, _recent):
        op.execute(change(False))
    op.execute("DROP FUNCTION offer_moved(uuid)")
    op.drop_column("offers", "store_ref")
