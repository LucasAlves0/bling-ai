"""Cada passagem de uma sessão por uma empresa tem o próprio número (AUD-02-01 e AUD-02-02, Issue 139).

Revisão: 0057
Anterior: 0056

Uma sessão troca de empresa e mantém o identificador. Quem perguntava só "esta sessão está na empresa A?" recebia sim
também depois de ela ir à B e voltar, e o que começou antes da troca recuperava a autorização. `epoch` conta as trocas:

- só um gatilho o escreve, e ele só cresce. Nem a API, dona das outras colunas pelas funções dela, consegue repeti-lo;
- `read_session` o devolve, e `session_access` o exige. Uma pergunta com o número antigo recebe não, para sempre;
- `session_holds` responde o mesmo dentro da transação de uma operação, com quem a transação diz ser;
- a tentativa de conexão com o Bling guarda o número da sessão que a começou.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0057"
down_revision = "0056"
branch_labels = None
depends_on = None

_API = "bling_ai_api"
_LIMITS = "integer, integer"
_READ = f"read_session(bytea, boolean, {_LIMITS})"
_OLD_ACCESS, _ACCESS = (
    f"session_access(uuid, uuid, uuid, {_LIMITS})",
    f"session_access(uuid, uuid, uuid, integer, {_LIMITS})",
)
_OLD_START = f"start_bling_attempt(text, uuid, uuid, integer, {_LIMITS})"
_START = f"start_bling_attempt(text, uuid, uuid, integer, integer, {_LIMITS})"
_HOLDS = "session_holds(uuid, integer)"

_COUNT = """
CREATE FUNCTION count_company_changes() RETURNS trigger
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
    NEW.epoch := OLD.epoch + CASE WHEN NEW.company_id IS DISTINCT FROM OLD.company_id THEN 1 ELSE 0 END;
    RETURN NEW;
END $$
"""

# Sem o prazo de inatividade: quem o confere é a entrada da requisição, que conhece os limites configurados.
_HOLDING = """
CREATE FUNCTION session_holds(p_session uuid, p_epoch integer) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
    SELECT EXISTS (
        SELECT FROM public.sessions s
        WHERE s.id = p_session AND s.epoch = p_epoch AND s.ended_at IS NULL AND s.expires_at > clock_timestamp()
          AND s.user_id = nullif(current_setting('app.user_id', true), '')::uuid
          AND s.company_id = nullif(current_setting('app.company_id', true), '')::uuid)
$$
"""


def _previous(number: str):
    return context.script.get_revision(number).module


def _change(text: str, *changes: tuple[str, str]) -> str:
    for old, new in changes:
        if text.count(old) != 1:
            raise RuntimeError("A função publicada não é a esperada.")
        text = text.replace(old, new)
    return text


def _current(name: str) -> str:
    """O texto que está no banco. `read_session` foi mudada por mais de uma migração, e nenhuma o guarda inteiro."""
    query = sa.text("SELECT pg_get_functiondef(CAST(:name AS regprocedure))")
    return op.get_bind().scalar(query, {"name": name}).replace("CREATE OR REPLACE FUNCTION", "CREATE FUNCTION", 1)


_READS_EPOCH = (
    ("confirmed_seconds integer)", "confirmed_seconds integer, epoch integer)"),
    (
        "        expires_at := known.expires_at;\n",
        "        expires_at := known.expires_at;\n        epoch := known.epoch;\n",
    ),
)


def _starts() -> str:
    return _change(
        _previous("0022")._START,
        ("p_session uuid, p_seconds", "p_session uuid, p_epoch integer, p_seconds"),
        (
            "user_id, session_id, base_generation, started_at",
            "user_id, session_id, session_epoch, base_generation, started_at",
        ),
        ("person, p_session, coalesce", "person, p_session, p_epoch, coalesce"),
        (
            "session_id = excluded.session_id,",
            "session_id = excluded.session_id, session_epoch = excluded.session_epoch,",
        ),
    )


def _replace(old: str, new: str, definition: str) -> None:
    op.execute(f"DROP FUNCTION {old}")
    op.execute(definition)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {new} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {new} TO {_API}")


def _starter_can(epoch: bool) -> str:
    text = _previous("0022")._STARTER_CAN.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
    return (
        _change(
            text,
            (
                "AND s.company_id = a.company_id\n",
                "AND s.company_id = a.company_id\n          AND s.epoch = a.session_epoch\n",
            ),
        )
        if epoch
        else text
    )


def upgrade() -> None:
    op.add_column("sessions", sa.Column("epoch", sa.Integer(), server_default=sa.text("1"), nullable=False))
    # As tentativas em andamento são de sessões que ainda não trocaram de empresa desde agora: todas estão no 1.
    op.add_column(
        "bling_attempts", sa.Column("session_epoch", sa.Integer(), server_default=sa.text("1"), nullable=False)
    )
    op.alter_column("bling_attempts", "session_epoch", server_default=None)
    op.execute(_COUNT)
    op.execute("REVOKE EXECUTE ON FUNCTION count_company_changes() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER count_company_changes BEFORE UPDATE ON sessions "
        "FOR EACH ROW EXECUTE FUNCTION count_company_changes()"
    )
    op.execute(_HOLDING)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {_HOLDS} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_HOLDS} TO {_API}")
    _replace(_READ, _READ, _change(_current(_READ), *_READS_EPOCH))
    access = _change(
        _previous("0018")._SESSION_ACCESS,
        ("p_company uuid, p_idle", "p_company uuid, p_epoch integer, p_idle"),
        ("AND s.company_id = p_company;", "AND s.company_id = p_company\n          AND s.epoch = p_epoch;"),
    )
    _replace(_OLD_ACCESS, _ACCESS, access)
    _replace(_OLD_START, _START, _starts())
    op.execute(_starter_can(epoch=True))


def downgrade() -> None:
    op.execute(_starter_can(epoch=False))
    _replace(_START, _OLD_START, _previous("0022")._START)
    _replace(_ACCESS, _OLD_ACCESS, _previous("0018")._SESSION_ACCESS)
    _replace(_READ, _READ, _change(_current(_READ), *((new, old) for old, new in _READS_EPOCH)))
    op.execute(f"DROP FUNCTION {_HOLDS}")
    op.execute("DROP TRIGGER count_company_changes ON sessions")
    op.execute("DROP FUNCTION count_company_changes()")
    op.drop_column("bling_attempts", "session_epoch")
    op.drop_column("sessions", "epoch")
