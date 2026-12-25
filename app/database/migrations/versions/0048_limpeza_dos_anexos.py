"""A limpeza dos anexos: o que ninguém usou, o que passou do prazo e o que ficou pela metade. Ver docs/ATTACHMENTS.md.

Revisão: 0048
Anterior: 0047

- Só o worker chama, e recebe de volta apenas contagens.
- Apagar a linha leva o conteúdo e os dados lidos juntos. Um arquivo que está sendo ligado a uma pergunta é pulado.
"""

from alembic import op

revision = "0048"
down_revision = "0047"
branch_labels = None
depends_on = None

_CLEAR = "clear_attachments(integer, integer)"
_FUNCTION = """
CREATE FUNCTION clear_attachments(p_days integer, p_limit integer, OUT unused integer, OUT old integer,
    OUT broken integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    v_now timestamptz := clock_timestamp();
BEGIN
    IF p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 1000 OR p_days < 30 THEN
        RAISE EXCEPTION 'Limites inválidos.' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    WITH chosen AS (
        SELECT a.id FROM public.attachments a
            WHERE a.question_id IS NULL AND a.created_at < v_now - interval '24 hours'
            ORDER BY a.created_at LIMIT p_limit FOR UPDATE SKIP LOCKED
    )
    DELETE FROM public.attachments a USING chosen WHERE a.id = chosen.id;
    GET DIAGNOSTICS unused = ROW_COUNT;
    WITH chosen AS (
        SELECT a.id FROM public.attachments a
            WHERE a.question_id IS NOT NULL AND a.created_at < v_now - make_interval(days => p_days)
            ORDER BY a.created_at LIMIT p_limit FOR UPDATE SKIP LOCKED
    )
    DELETE FROM public.attachments a USING chosen WHERE a.id = chosen.id;
    GET DIAGNOSTICS old = ROW_COUNT;
    -- Não deveria existir: aprovar e recusar mudam as duas tabelas juntas. Se existir, não pode ficar.
    WITH chosen AS (
        SELECT a.id FROM public.attachments a
            WHERE a.state::text IN ('ready', 'rejected')
                AND (a.state = 'ready') <> EXISTS (
                    SELECT FROM public.attachment_contents c WHERE c.attachment_id = a.id
                        AND (c.approved OR a.state = 'rejected')
                )
            ORDER BY a.created_at LIMIT p_limit FOR UPDATE SKIP LOCKED
    )
    DELETE FROM public.attachments a USING chosen WHERE a.id = chosen.id;
    GET DIAGNOSTICS broken = ROW_COUNT;
END $$
"""


def upgrade() -> None:
    op.execute(_FUNCTION)
    op.execute(f"REVOKE ALL ON FUNCTION {_CLEAR} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_CLEAR} TO bling_ai_worker")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION {_CLEAR}")
