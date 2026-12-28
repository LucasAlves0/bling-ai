"""O provisionamento só altera o servidor e o banco deste projeto."""

import unittest
from unittest.mock import patch

import psycopg
from alembic import command
from support import PROJECT, DatabaseTestCase, alembic_config, test_settings

from app.config import MigrationDatabase
from ops import provision
from ops.server import OpsError

ACCESS = "SELECT datacl::text FROM pg_database WHERE datname = current_database() AND %s = 1"


class WrongDatabaseTests(DatabaseTestCase):
    """O servidor é o certo, mas POSTGRES_DB aponta para um banco que não é nosso."""

    migrated = False

    def provision(self) -> None:
        provision.provision(self.server(), [test_settings(kind) for kind in provision.ROLES])

    def refused(self, reason: str) -> None:
        owners = "SELECT relname, relowner::regrole::text FROM pg_class WHERE relnamespace = 'public'::regnamespace"
        before = self.value(ACCESS, 1), self.query(owners)
        with self.assertRaisesRegex(OpsError, reason):
            self.provision()
        self.assertEqual((self.value(ACCESS, 1), self.query(owners)), before)

    async def test_database_of_another_project_is_refused(self):
        self.query("REVOKE ALL ON SCHEMA public FROM bling_ai_migracao")
        self.query("CREATE TABLE pedidos_de_outro_sistema (id int)")
        self.refused("não são deste projeto")
        # Outro projeto que também usa o Alembic e numera a partir de 0001.
        self.query("CREATE TABLE alembic_version (version_num varchar(32))")
        self.query("INSERT INTO alembic_version VALUES ('0001')")
        self.refused("não são deste projeto")

    async def test_unknown_version_is_refused(self):
        command.upgrade(alembic_config(self.settings(MigrationDatabase)), "head")
        self.provision()
        self.query("UPDATE alembic_version SET version_num = '9999'")
        self.refused("desta versão")

    async def test_empty_database_is_accepted_and_repeating_is_safe(self):
        for _ in range(2):
            self.provision()
        config = alembic_config(self.settings(MigrationDatabase))
        command.upgrade(config, "head")
        command.downgrade(config, "base")  # sobra só a tabela de controle, vazia
        self.provision()

    async def test_databases_of_the_server_itself_are_refused(self):
        server = self.server()
        # Montado sem a trava dos testes, que recusa este nome; o provisionamento precisa recusar sozinho.
        server.settings = server.settings.model_copy(update={"db": "postgres"})
        with self.assertRaisesRegex(OpsError, "próprio PostgreSQL"):
            provision.provision(server, [test_settings(kind) for kind in provision.ROLES])


class WrongServerTests(DatabaseTestCase):
    migrated = False

    async def test_command_refuses_before_changing_anything(self):
        # Os papéis são do servidor inteiro, e outro processo de testes pode regravar as senhas deles agora mesmo.
        # Por isso não se compara o que está no servidor: confere-se que o comando nem chegou a falar com ele.
        configured = patch.object(provision, "require_database_settings", side_effect=self.settings)
        connecting = patch.object(psycopg, "connect", side_effect=AssertionError("falou com o servidor"))
        with configured, connecting, self.assertRaisesRegex(SystemExit, "não está em execução"):
            provision.main(["--project", "projeto-inexistente"])
        with configured:
            provision.main(["--project", PROJECT])


if __name__ == "__main__":
    unittest.main()
