"""Qual depósito do Bling é de qual unidade. Desenho em docs/PRODUCTS.md.

Revisão: 0027
Anterior: 0026

`bling_deposit_links` segue as mesmas regras das lojas (0023): código opaco, um dono só, geração da conexão em que
alguém confirmou, e leitura limitada pelo banco às unidades que a pessoa alcança. As funções saem das de lojas.
Um depósito não é uma loja, e um código igual nos dois não quer dizer nada: por isso, outra tabela.
"""

import sqlalchemy as sa
from alembic import context, op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None

_API, _TABLE = "bling_ai_api", "bling_deposit_links"
_AUDITED = "'deposit_link.confirmed', 'deposit_link.removed'"


def _previous(number: str):
    return context.script.get_revision(number).module


def _known() -> str:
    rules = _previous("0026")
    return f"{rules._known()}, {rules._AUDITED}"


def _allow(actions: str) -> None:
    _previous("0016")._check("ck_audit_events_action_known", "audit_events", f"action::text IN ({actions})")


def _functions() -> dict[str, str]:
    link = _previous("0025")._new()[0]["link_bling_store(text, integer, text, uuid)"]
    return {
        name: source.replace("bling_store", "bling_deposit")
        for name, source in (
            ("link_bling_deposit(text, integer, text, uuid)", link),
            ("unlink_bling_deposit(uuid)", _previous("0023")._UNLINK_STORE),
        )
    }


def _closing(*, deposits: bool) -> str:
    source = _previous("0023")._CLOSE.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION")
    stores = source[
        source.index("        UPDATE public.bling_store_links") : source.index("        UPDATE public.comp")
    ]
    return source.replace(stores, stores + stores.replace("bling_store_links", _TABLE)) if deposits else source


def upgrade() -> None:
    links = _previous("0023")
    links._create_links(
        _TABLE,
        sa.Column("unit_id", sa.Uuid(), nullable=False),
        rules=(links._unit_key(_TABLE),),
        unique=["company_id", "connector", "external_id"],
        reasons="'removed', 'unit_closed'",
    )
    _allow(f"{_known()}, {_AUDITED}")
    functions = _functions()
    for statement in (*functions.values(), _closing(deposits=True)):
        op.execute(statement)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {', '.join(functions)} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {', '.join(functions)} TO {_API}")
    op.execute(f"ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY within_reach ON {_TABLE} FOR SELECT TO {_API} USING ({links._POLICIES['bling_store_links']})"
    )
    op.execute(f"GRANT SELECT ON {_TABLE} TO {_API}")


def downgrade() -> None:
    # Os vínculos se perdem e são confirmados de novo. A trilha não: depois do primeiro registro, o banco recusa.
    op.execute(_closing(deposits=False))
    op.execute(f"DROP FUNCTION {', '.join(_functions())}")
    op.drop_table(_TABLE)
    _allow(_known())
