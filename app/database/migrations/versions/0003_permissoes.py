"""O que a API e o worker podem fazer em cada tabela.

Revisão: 0003
Anterior: 0002

Os papéis são criados antes, por ops/provision.py. Ficam aqui só as permissões, porque mudam
junto com as tabelas. Uma tabela nova não é acessível até uma migração conceder o acesso.
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

_API, _WORKER = "bling_ai_api", "bling_ai_worker"
_ORGANIZATION = "companies, units, users, company_memberships, unit_memberships"
_JOBS, _EVENTS, _WORKERS = (f"fila.procrastinate_{name}" for name in ("jobs", "events", "workers"))

# Sem DELETE nos cadastros: pessoas e unidades são desativadas, não apagadas.
_GRANTS = (
    f"SELECT, INSERT, UPDATE ON {_ORGANIZATION} TO {_API}",
    f"USAGE ON SCHEMA fila TO {_API}, {_WORKER}",
    # Enfileirar é só acrescentar: a API não lê os argumentos nem muda uma tarefa.
    f"INSERT, SELECT (id) ON {_JOBS} TO {_API}",
    f"INSERT ON {_EVENTS} TO {_API}",
    f"USAGE ON SEQUENCE {_JOBS}_id_seq, {_EVENTS}_id_seq TO {_API}",
    f"SELECT, INSERT ON task_results TO {_WORKER}",
    f"SELECT, UPDATE ON {_JOBS} TO {_WORKER}",
    f"SELECT, INSERT ON {_EVENTS} TO {_WORKER}",
    f"USAGE ON SEQUENCE {_EVENTS}_id_seq TO {_WORKER}",
    f"SELECT, INSERT, UPDATE, DELETE ON {_WORKERS} TO {_WORKER}",
)


def upgrade() -> None:
    found = sa.text("SELECT count(*) FROM pg_roles WHERE rolname IN (:api, :worker)")
    if op.get_bind().scalar(found, {"api": _API, "worker": _WORKER}) != 2:
        raise RuntimeError("Faltam os papéis do banco. Execute antes: python -m ops.provision")
    for grant in _GRANTS:
        op.execute(f"GRANT {grant}")


def downgrade() -> None:
    for grant in reversed(_GRANTS):
        op.execute(f"REVOKE {grant.replace(' TO ', ' FROM ')}")
