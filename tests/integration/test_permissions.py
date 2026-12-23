"""O que cada papel do PostgreSQL pode e não pode fazer, conferido no próprio servidor."""

import unittest
from importlib import import_module
from unittest.mock import patch

import psycopg
from alembic import command
from psycopg.errors import InsufficientPrivilege, ReadOnlySqlTransaction
from support import DatabaseTestCase, alembic_config, provision_test_roles, test_settings

from app.config import AdminDatabase, ApiDatabase, BackupDatabase, MigrationDatabase, WorkerDatabase
from ops.provision import ROLES, provision

PRIVILEGES = "SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER", "MAINTAIN"
ORGANIZATION = "companies", "users", "units", "company_memberships", "unit_memberships"
# A mesma matriz de docs/DATABASE.md. O que não está aqui precisa ser recusado.
GRANTED = {
    "bling_ai_api": {
        "public.companies": {"SELECT"},
        "public.users": {"SELECT"},
        **{f"public.{table}": {"SELECT", "INSERT"} for table in ORGANIZATION[2:]},
        "public.audit_events": {"SELECT"},
        "fila.procrastinate_jobs": {"INSERT"},
        "fila.procrastinate_events": {"INSERT"},
    },
    "bling_ai_worker": {
        "public.task_results": {"SELECT", "INSERT"},
        "fila.procrastinate_jobs": {"SELECT", "UPDATE"},
        "fila.procrastinate_events": {"SELECT", "INSERT"},
        "fila.procrastinate_workers": {"SELECT", "INSERT", "UPDATE", "DELETE"},
    },
}
# O que vale só para algumas colunas não aparece na lista acima: (papel, tabela, permissão) → colunas.
COLUMNS = {
    ("bling_ai_api", "public.units", "UPDATE"): {"name", "updated_at", "deactivated_at"},
    ("bling_ai_api", "public.company_memberships", "UPDATE"): {
        "role",
        "can_view_costs",
        "can_curate",
        "updated_at",
        "deactivated_at",
    },
    ("bling_ai_api", "public.unit_memberships", "UPDATE"): {"updated_at", "deactivated_at"},
    # Sem id, recorded_by e occurred_at: quem registra não escolhe a data nem se passa por outro processo.
    ("bling_ai_api", "public.audit_events", "INSERT"): {
        "company_id",
        "unit_id",
        "actor_id",
        "action",
        "resource_type",
        "resource_id",
        "outcome",
        "correlation_id",
    },
    ("bling_ai_api", "fila.procrastinate_jobs", "SELECT"): {"id"},
}


class PermissionTests(DatabaseTestCase):
    def attempt(self, kind, statement: str) -> None:
        with psycopg.connect(**self.settings(kind).connection("permissoes"), autocommit=True) as connection:
            connection.execute(statement)

    def refused(self, kind, *statements: str) -> None:
        for statement in statements:
            with self.subTest(role=kind.role, statement=statement), self.assertRaises(InsufficientPrivilege):
                self.attempt(kind, statement)

    def test_table_permissions_match_the_documented_matrix(self):
        tables = [
            name
            for (name,) in self.query(
                "SELECT format('%%s.%%s', schemaname, tablename) FROM pg_tables WHERE schemaname IN ('public', 'fila')"
                " AND %s::text IS NOT NULL",
                "",
            )
        ]
        self.assertEqual(len(tables), 12)
        for kind in ROLES:
            for table in tables:
                if kind is MigrationDatabase:
                    expected = set(PRIVILEGES)
                elif kind is BackupDatabase:
                    expected = {"SELECT"}
                else:
                    expected = GRANTED[kind.role].get(table, set())
                query = "SELECT p FROM unnest(%s::text[]) AS p WHERE has_table_privilege(%s, %s, p)"
                found = {privilege for (privilege,) in self.query(query, list(PRIVILEGES), kind.role, table)}
                with self.subTest(role=kind.role, table=table):
                    self.assertEqual(found, expected)

    def test_column_permissions_match_the_documented_matrix(self):
        granted = self.query(
            "SELECT grantee::regrole::text, format('%%s.%%s', n.nspname, r.relname), privilege_type, a.attname "
            "FROM pg_attribute a JOIN pg_class r ON r.oid = a.attrelid JOIN pg_namespace n ON n.oid = r.relnamespace, "
            "aclexplode(a.attacl) WHERE n.nspname = ANY(%s)",
            ["public", "fila"],
        )
        found: dict = {}
        for role, table, privilege, column in granted:
            found.setdefault((role, table, privilege), set()).add(column)
        self.assertEqual(found, COLUMNS)

    def test_functions_are_closed_to_everyone_else(self):
        """Uma função SECURITY DEFINER lê com o poder da dona: quem pode chamá-la precisa estar na lista."""
        query = (
            "SELECT p.proname, p.prosecdef, p.proconfig, ARRAY(SELECT role FROM unnest(%s::text[]) AS role "
            "WHERE has_function_privilege(role, p.oid, 'EXECUTE')) "
            "FROM pg_proc p WHERE p.pronamespace = 'public'::regnamespace ORDER BY 1"
        )
        safe_path, api = ['search_path=""'], ["bling_ai_api"]
        self.assertEqual(
            self.query(query, ["bling_ai_api", "bling_ai_worker", "bling_ai_backup", "pg_monitor"]),
            [
                ("actor_company", True, safe_path, api),
                ("actor_role", True, safe_path, api),
                ("guard_extra_permissions", False, safe_path, []),
                ("keep_an_owner", True, safe_path, []),
                ("person_choosing", True, safe_path, api),
                ("refuse_change", False, safe_path, []),
            ],
        )

    def test_roles_have_no_administrative_attributes(self):
        attributes = "rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls, rolcanlogin"
        for kind in ROLES:
            row = self.query(f"SELECT {attributes} FROM pg_roles WHERE rolname = %s", kind.role)  # noqa: S608
            # Só o backup lê todas as empresas de uma vez; a API e o worker nunca ignoram o filtro.
            reads_all = kind is BackupDatabase
            self.assertEqual(row, [(False, False, False, False, reads_all, True)], kind.role)
        members = self.query(
            "SELECT member::regrole::text, roleid::regrole::text FROM pg_auth_members "
            "WHERE member::regrole::text = ANY(%s) OR roleid::regrole::text = ANY(%s)",
            *[[kind.role for kind in ROLES]] * 2,
        )
        self.assertEqual(members, [("bling_ai_backup", "pg_read_all_data")])

    def test_only_scrambled_passwords_are_stored(self):
        stored = self.query("SELECT rolpassword FROM pg_authid WHERE rolname LIKE 'bling\\_ai\\_%%' AND %s = 1", 1)
        self.assertTrue(all(value.startswith("SCRAM-SHA-256$") for (value,) in stored))

    def test_api_and_worker_cannot_administer_or_change_the_structure(self):
        for kind in (ApiDatabase, WorkerDatabase):
            self.refused(
                kind,
                "CREATE TABLE nova (id int)",
                "CREATE TEMP TABLE nova (id int)",
                "CREATE SCHEMA novo",
                "ALTER TABLE companies ADD COLUMN extra int",
                "DROP TABLE companies",
                "TRUNCATE companies",
                "ALTER TABLE fila.procrastinate_jobs DISABLE TRIGGER ALL",
                "SELECT * FROM alembic_version",
                "CREATE DATABASE bling_ai_test_nova",
                "CREATE ROLE novo",
                "ALTER ROLE bling_ai_migracao PASSWORD 'x'",
                "SET ROLE bling_ai_migracao",
                "SELECT rolpassword FROM pg_authid",
                "SELECT pg_read_file('postgresql.conf')",
                "COPY (SELECT 1) TO PROGRAM 'true'",
                "ALTER SYSTEM SET log_min_messages = 'debug5'",
            )

    def test_api_cannot_read_or_change_tasks(self):
        self.attempt(ApiDatabase, "SELECT id FROM fila.procrastinate_jobs")  # o necessário para enfileirar
        self.refused(
            ApiDatabase,
            "SELECT args FROM fila.procrastinate_jobs",
            "UPDATE fila.procrastinate_jobs SET status = 'todo'",
            "SELECT * FROM task_results",
            "DELETE FROM users",
            "INSERT INTO companies (name) VALUES ('x')",
            "INSERT INTO users (name, email) VALUES ('x', 'x@demo.example')",
            "UPDATE users SET email = 'x@demo.example'",
            "UPDATE company_memberships SET company_id = gen_random_uuid()",
            "UPDATE audit_events SET outcome = 'succeeded'",
            "DELETE FROM audit_events",
            "ALTER TABLE units DISABLE ROW LEVEL SECURITY",
            "DROP POLICY current_company ON units",
        )

    def test_worker_cannot_read_people(self):
        self.refused(
            WorkerDatabase,
            "SELECT * FROM users",
            "INSERT INTO companies (name) VALUES ('x')",
            "DELETE FROM task_results",
            "UPDATE task_results SET key = 'x'",
        )

    def test_backup_reads_everything_and_writes_nothing(self):
        self.attempt(BackupDatabase, "SELECT * FROM users")
        self.attempt(BackupDatabase, "SELECT * FROM fila.procrastinate_jobs")
        with self.assertRaises(ReadOnlySqlTransaction):
            self.attempt(BackupDatabase, "CREATE TABLE nova (id int)")
        # A configuração de só leitura pode ser desligada pelo próprio papel; a falta de permissão, não.
        self.query(f"ALTER ROLE bling_ai_backup IN DATABASE {self.name} SET default_transaction_read_only = off")
        self.refused(
            BackupDatabase,
            "INSERT INTO companies (name) VALUES ('x')",
            "CREATE TABLE nova (id int)",
            "SELECT nextval('fila.procrastinate_jobs_id_seq')",
        )

    def test_migration_role_changes_tables_but_not_the_server(self):
        self.attempt(MigrationDatabase, "CREATE TABLE nova (id int); DROP TABLE nova")
        self.refused(
            MigrationDatabase,
            "CREATE DATABASE bling_ai_test_nova",
            "CREATE ROLE novo",
            "SELECT rolpassword FROM pg_authid",
            "COPY (SELECT 1) TO PROGRAM 'true'",
        )

    def test_new_tables_are_closed_until_a_migration_opens_them(self):
        self.attempt(MigrationDatabase, "CREATE TABLE nova (id int)")
        for kind in (ApiDatabase, WorkerDatabase):
            self.refused(kind, "SELECT * FROM nova")

    def test_other_roles_cannot_enter(self):
        public = self.value("SELECT has_database_privilege('pg_monitor', current_database(), 'CONNECT') OR %s", False)
        self.assertFalse(public)


class ExistingDatabaseTests(DatabaseTestCase):
    """Um banco criado na versão anterior, quando o administrador era dono de tudo."""

    migrated = False

    def test_ownership_moves_and_data_stays(self):
        administrator, server = self.settings(AdminDatabase), self.server()
        command.upgrade(alembic_config(administrator), "0002")
        self.query("INSERT INTO companies (name) VALUES ('Já existia')")
        provision_test_roles()
        for _ in range(2):  # repetir não muda nada
            provision(server, [test_settings(kind) for kind in ROLES])
        foreign = """
            SELECT relname FROM pg_class WHERE relnamespace::regnamespace::text = ANY(%(s)s)
                AND relowner <> 'bling_ai_migracao'::regrole
            UNION ALL SELECT proname FROM pg_proc WHERE pronamespace::regnamespace::text = ANY(%(s)s)
                AND proowner <> 'bling_ai_migracao'::regrole
            UNION ALL SELECT typname FROM pg_type WHERE typnamespace::regnamespace::text = ANY(%(s)s)
                AND typowner <> 'bling_ai_migracao'::regrole
        """
        with psycopg.connect(**administrator.connection("conferencia")) as connection:
            self.assertEqual(connection.execute(foreign, {"s": ["public", "fila"]}).fetchall(), [])
        command.upgrade(alembic_config(self.settings(MigrationDatabase)), "head")
        self.assertEqual(self.query("SELECT name FROM companies"), [("Já existia",)])


class MissingRolesTests(unittest.TestCase):
    def test_migration_asks_for_the_roles_first(self):
        for name in ("0003_permissoes", "0005_isolamento"):
            revision = import_module(f"app.database.migrations.versions.{name}")
            with self.subTest(name=name), patch.object(revision, "op") as operations:
                operations.get_bind.return_value.scalar.return_value = 0
                with self.assertRaisesRegex(RuntimeError, "ops.provision"):
                    revision.upgrade()
                operations.execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
