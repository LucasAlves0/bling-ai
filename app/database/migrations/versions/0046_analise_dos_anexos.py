"""A análise dos anexos: quem pega um arquivo, por quanto tempo e como ele termina. Desenho em docs/ATTACHMENTS.md.

Revisão: 0046
Anterior: 0045

- O worker pega um arquivo por um prazo, com um código novo (`lease`). Só quem tem o código atual pode terminar: uma
  resposta atrasada, de um worker que travou, não muda nada nem traz de volta um arquivo apagado.
- **A API não chama nenhuma destas funções**, e o worker não lê as tabelas. Aprovar troca o conteúdo pela cópia limpa,
  na mesma gravação; recusar apaga os bytes.
- Três quedas seguidas recusam o arquivo. Uma análise indisponível não conta: ele volta a esperar.
- Quem perdeu o acesso não tem os arquivos analisados.
"""

import sqlalchemy as sa
from alembic import op

revision = "0046"
down_revision = "0045"
branch_labels = None
depends_on = None

_WORKER = "bling_ai_worker"
_CLAIM = "claim_attachment(integer)"
_FINISH = "finish_attachment(uuid, uuid, text, bytea, integer, integer, integer)"
_RELEASE = "release_attachment(uuid, uuid, integer)"

_FUNCTIONS = (
    """
CREATE FUNCTION claim_attachment(p_seconds integer, OUT attachment uuid, OUT lease uuid, OUT kind text,
    OUT content bytea)
RETURNS SETOF record
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    v_now timestamptz := clock_timestamp();
BEGIN
    IF p_seconds IS NULL OR p_seconds NOT BETWEEN 1 AND 600 THEN
        RAISE EXCEPTION 'Prazo inválido.' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    WITH broken AS (
        SELECT a.id FROM public.attachments a
            WHERE a.state = 'processing' AND a.lease_until < v_now AND a.attempts >= 3 FOR UPDATE SKIP LOCKED
    ), refused AS (
        UPDATE public.attachments a SET state = 'rejected', reason = 'falha', ended_at = v_now,
                lease = NULL, lease_until = NULL
            FROM broken WHERE a.id = broken.id RETURNING a.id
    )
    DELETE FROM public.attachment_contents c USING refused WHERE c.attachment_id = refused.id;
    RETURN QUERY
    WITH next AS (
        SELECT a.id FROM public.attachments a
            JOIN public.company_memberships m ON m.company_id = a.company_id AND m.user_id = a.user_id
            JOIN public.users u ON u.id = a.user_id
            JOIN public.companies e ON e.id = a.company_id
            WHERE ((a.state = 'quarantine' AND (a.retry_at IS NULL OR a.retry_at <= v_now))
                    OR (a.state = 'processing' AND a.lease_until < v_now))
                AND m.deactivated_at IS NULL AND u.deactivated_at IS NULL AND e.deactivated_at IS NULL
            ORDER BY a.created_at, a.id LIMIT 1 FOR UPDATE OF a SKIP LOCKED
    ), taken AS (
        UPDATE public.attachments a SET state = 'processing', attempts = a.attempts + 1, lease = gen_random_uuid(),
                lease_until = v_now + make_interval(secs => p_seconds), retry_at = NULL
            FROM next WHERE a.id = next.id RETURNING a.id, a.lease, a.kind
    )
    SELECT taken.id, taken.lease, taken.kind::text, c.content
        FROM taken JOIN public.attachment_contents c ON c.attachment_id = taken.id;
END $$
""",
    """
CREATE FUNCTION finish_attachment(p_id uuid, p_lease uuid, p_reason text, p_content bytea, p_pages integer,
    p_width integer, p_height integer)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    IF (p_reason IS NULL) = (p_content IS NULL) THEN
        RAISE EXCEPTION 'Ou o arquivo é aprovado, ou é recusado.' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    UPDATE public.attachments a SET state = CASE WHEN p_reason IS NULL THEN 'ready' ELSE 'rejected' END,
            reason = p_reason, size = coalesce(octet_length(p_content), a.size), pages = p_pages, width = p_width,
            height = p_height, ended_at = clock_timestamp(), lease = NULL, lease_until = NULL
        WHERE a.id = p_id AND a.state = 'processing' AND a.lease = p_lease;
    IF NOT FOUND THEN RETURN false; END IF;
    IF p_reason IS NULL THEN
        UPDATE public.attachment_contents c SET content = p_content, approved = true WHERE c.attachment_id = p_id;
    ELSE
        DELETE FROM public.attachment_contents c WHERE c.attachment_id = p_id;
    END IF;
    RETURN true;
END $$
""",
    """
CREATE FUNCTION release_attachment(p_id uuid, p_lease uuid, p_seconds integer)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
    UPDATE public.attachments a SET state = 'quarantine', attempts = a.attempts - 1, lease = NULL,
            lease_until = NULL, retry_at = clock_timestamp() + make_interval(secs => p_seconds)
        WHERE a.id = p_id AND a.state = 'processing' AND a.lease = p_lease;
    RETURN FOUND;
END $$
""",
)


def upgrade() -> None:
    op.add_column("attachments", sa.Column("attempts", sa.SmallInteger(), server_default="0", nullable=False))
    op.add_column("attachments", sa.Column("lease", sa.Uuid(), nullable=True))
    op.add_column("attachments", sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True))
    op.add_column("attachments", sa.Column("retry_at", sa.DateTime(timezone=True), nullable=True))
    # Um arquivo em análise de antes desta revisão não tem dono do prazo: volta a esperar.
    op.execute("UPDATE attachments SET state = 'quarantine' WHERE state = 'processing'")
    op.create_check_constraint(
        op.f("ck_attachments_lease_while_processing"),
        "attachments",
        "(state = 'processing') = (lease IS NOT NULL) AND (lease IS NULL) = (lease_until IS NULL)",
    )
    op.create_check_constraint(op.f("ck_attachments_attempts_counted"), "attachments", "attempts BETWEEN 0 AND 3")
    op.create_index(
        "ix_attachments_waiting",
        "attachments",
        ["created_at", "id"],
        postgresql_where=sa.text("state::text IN ('quarantine', 'processing')"),
    )
    for function in _FUNCTIONS:
        op.execute(function)
    for name in (_CLAIM, _FINISH, _RELEASE):
        op.execute(f"REVOKE ALL ON FUNCTION {name} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {name} TO {_WORKER}")


def downgrade() -> None:
    for name in (_CLAIM, _FINISH, _RELEASE):
        op.execute(f"DROP FUNCTION {name}")
    op.drop_index("ix_attachments_waiting", "attachments")
    op.drop_constraint(op.f("ck_attachments_attempts_counted"), "attachments")
    op.drop_constraint(op.f("ck_attachments_lease_while_processing"), "attachments")
    for name in ("retry_at", "lease_until", "lease", "attempts"):
        op.drop_column("attachments", name)
