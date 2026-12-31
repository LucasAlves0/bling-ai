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
# A mesma matriz de docs/DATABASE.md. O que não está aqui precisa ser recusado.
GRANTED = {
    "bling_ai_api": {
        "public.companies": {"SELECT"},
        "public.users": {"SELECT"},
        "public.units": {"SELECT", "INSERT"},
        "public.unit_memberships": {"SELECT", "INSERT"},
        "public.company_memberships": {"SELECT"},  # um vínculo só nasce pelo aceite de um convite
        "public.invitation_units": {"SELECT", "INSERT"},
        "public.audit_events": {"SELECT"},
        "public.bling_connections": {"SELECT"},
        "public.bling_credentials": {"SELECT"},  # cifrados: a chave não está no banco
        "public.bling_health": {"SELECT"},
        "public.bling_store_links": {"SELECT"},
        "public.bling_person_links": {"SELECT"},
        "fila.procrastinate_jobs": {"INSERT"},
        "fila.procrastinate_events": {"INSERT"},
        "public.business_rules": {"SELECT"},
        "public.bling_deposit_links": {"SELECT"},
        "public.pos_orders": {"SELECT"},
        "public.pos_companies": {"SELECT"},
        "public.offer_rules": {"SELECT"},
        "public.offer_rule_versions": {"SELECT"},
        "public.offer_settings": {"SELECT"},
        "public.offer_decisions": {"SELECT"},
        "public.offers": {"SELECT"},
        "public.conversations": {"SELECT", "INSERT", "DELETE"},
        "public.chat_questions": {"SELECT", "INSERT"},
        "public.chat_answers": {"SELECT", "INSERT"},
        "public.chat_memory": {"SELECT", "INSERT", "DELETE"},
        "public.chat_memories": {"SELECT", "INSERT", "DELETE"},
        "public.chat_temporary_runs": {"SELECT", "INSERT", "DELETE"},
        "public.assistant_settings": {"SELECT"},
        "public.ai_usage": {"SELECT"},
        "public.web_settings": {"SELECT"},
        "public.web_searches": {"SELECT"},
        "public.attachments": {"SELECT", "DELETE"},
        "public.attachment_contents": {"SELECT"},
        "public.attachment_fields": {"SELECT"},
        "public.alert_settings": {"SELECT"},
        "public.alert_rules": {"SELECT"},
        "public.learning_runs": {"SELECT"},
        "public.learning_pairs": {"SELECT"},
        "public.learning_reviews": {"SELECT"},
        "public.learning_publications": {"SELECT"},
        "public.learning_rules": {"SELECT"},
        "public.knowledge_publications": {"SELECT"},
        "public.knowledge_entries": {"SELECT"},
        "public.knowledge_codes": {"SELECT"},
        "public.knowledge_candidates": {"SELECT"},
        "public.knowledge_contributions": {"SELECT"},
        "public.knowledge_contribution_versions": {"SELECT"},
        "public.knowledge_contribution_reviews": {"SELECT"},
        "public.library_documents": {"SELECT"},  # `library_files`, a quarentena, ninguém lê
        "public.library_versions": {"SELECT"},
        "public.library_passages": {"SELECT"},
    },
    "bling_ai_worker": {
        "public.task_results": {"SELECT", "INSERT"},
        "fila.procrastinate_jobs": {"SELECT", "UPDATE"},
        "fila.procrastinate_events": {"SELECT", "INSERT"},
        "fila.procrastinate_workers": {"SELECT", "INSERT", "UPDATE", "DELETE"},
        "public.bling_connections": {"SELECT"},
        "public.bling_credentials": {"SELECT"},
        "public.business_rules": {"SELECT"},
        "public.offer_rules": {"SELECT"},
        "public.offer_rule_versions": {"SELECT"},
        "public.learning_rules": {"SELECT"},  # quais regras ignorar com o recurso desligado
        "public.knowledge_publications": {"SELECT"},  # abrir e encerrar, só pelas funções
        "public.knowledge_entries": {"INSERT"},
        "public.knowledge_codes": {"INSERT"},
        "public.knowledge_candidates": {"INSERT"},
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
    ("bling_ai_api", "public.conversations", "UPDATE"): {"title", "last_at", "pinned_at", "archived_at"},
    ("bling_ai_api", "public.chat_memory", "UPDATE"): {"enabled", "changed_at"},
    ("bling_ai_api", "public.chat_memories", "UPDATE"): {"body", "changed_at"},
    ("bling_ai_api", "public.chat_temporary_runs", "UPDATE"): {"stopped"},
    # A pergunta e de quem ela é não mudam. Um gatilho recusa mudar uma resposta que já terminou.
    ("bling_ai_api", "public.attachments", "UPDATE"): {"question_id"},
    ("bling_ai_api", "public.attachment_fields", "UPDATE"): {"confirmed", "confirmed_at"},
    ("bling_ai_api", "public.chat_questions", "UPDATE"): {"shown_attempt"},  # só a versão escolhida
    ("bling_ai_api", "public.chat_answers", "UPDATE"): {
        "state",
        "kind",
        "body",
        "detail",
        "needs",
        "units",
        "failure",
        "rating",
        "ended_at",
    },
    # Sem o hash nem a sessão do computador.
    ("bling_ai_api", "public.computers", "SELECT"): {
        "id",
        "company_id",
        "user_id",
        "unit_id",
        "label",
        "check_code",
        "requested_at",
        "approved_by",
        "approved_at",
        "expires_at",
        "seen_at",
        "ended_at",
        "end_reason",
    },
    # Sem failed_attempts e accepted_by na leitura, nem status na criação.
    ("bling_ai_api", "public.invitations", "SELECT"): {
        "id",
        "company_id",
        "email",
        "role",
        "invited_by",
        "replaces_id",
        "status",
        "created_at",
        "expires_at",
        "closed_at",
    },
    ("bling_ai_api", "public.invitations", "INSERT"): {
        "id",
        "company_id",
        "email",
        "role",
        "invited_by",
        "replaces_id",
        "expires_at",
    },
    ("bling_ai_api", "public.invitations", "UPDATE"): {"status", "closed_at"},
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
        self.assertEqual(len(tables), 81)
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
        safe_path, api, worker = ['search_path=""'], ["bling_ai_api"], ["bling_ai_worker"]
        both = [*api, *worker]  # a conexão com o Bling, que o worker usa em nome da empresa
        self.assertEqual(
            self.query(query, ["bling_ai_api", "bling_ai_worker", "bling_ai_backup", "pg_monitor"]),
            [
                ("accept_invitation", True, safe_path, api),
                ("activate_alert_rule", True, safe_path, api),
                ("activate_factor", True, safe_path, api),
                ("actor_company", True, safe_path, both),
                ("actor_curates", True, safe_path, api),
                ("actor_generations", True, safe_path, api),
                ("actor_manages", True, safe_path, api),
                ("actor_person", True, safe_path, api),
                ("actor_reaches_unit", True, safe_path, api),
                ("actor_role", True, safe_path, both),
                ("actor_sale_codes", True, safe_path, api),
                ("actor_sale_stores", True, safe_path, api),
                ("add_attachment", True, safe_path, api),
                ("add_learning_rule", True, safe_path, api),
                ("add_library_version", True, safe_path, api),
                ("alert_applies", True, safe_path, []),
                ("alert_moment", True, safe_path, []),
                ("alert_occurrence", True, safe_path, []),
                ("alert_unit", True, safe_path, []),
                ("already_participates", True, safe_path, api),
                ("answer_bling_attempt", True, safe_path, api),
                ("answer_offer", True, safe_path, api),
                ("archive_offer_rule", True, safe_path, api),
                ("ask_offer_decision", True, safe_path, []),
                ("authorize_computer", True, safe_path, api),
                ("begin_acceptance", True, safe_path, api),
                ("begin_bling_renewal", True, safe_path, both),
                ("begin_factor_check", True, safe_path, api),
                ("begin_password_reset", True, safe_path, api),
                ("begin_reauthentication", True, safe_path, api),
                ("begin_sign_in", True, safe_path, api),
                ("bling_attempt_is_alive", False, safe_path, []),
                ("bling_link_holds", True, safe_path, []),
                ("bling_pause", True, safe_path, both),
                ("bling_starter_can", False, safe_path, []),
                ("bling_turn_keys", False, safe_path, []),
                ("cancel_bling_attempt", True, safe_path, api),
                ("cancel_email_change", True, safe_path, api),
                ("carries_link", False, safe_path, []),
                ("change_own_name", True, safe_path, api),
                ("change_password", True, safe_path, api),
                ("chat_answer_is_final", False, safe_path, []),
                ("chat_fold", False, safe_path, api),
                ("check_offer", True, safe_path, []),
                ("choose_company", True, safe_path, api),
                ("claim_attachment", True, safe_path, worker),
                ("claim_due_pos_order", True, safe_path, worker),
                ("claim_learning_run", True, safe_path, worker),
                ("claim_library_file", True, safe_path, worker),
                ("claim_offer_decision", True, safe_path, worker),
                ("claim_offer_push", True, safe_path, worker),
                ("claim_pos_listing", True, safe_path, worker),
                ("claim_pos_order", True, safe_path, worker),
                ("clear_attachments", True, safe_path, worker),
                ("clear_attempts", False, safe_path, []),
                ("clear_password_refusals", False, safe_path, []),
                ("close_all_sessions", True, safe_path, api),
                ("close_invitation_email", True, safe_path, []),
                ("close_links", True, safe_path, []),
                ("close_member_sessions", True, safe_path, api),
                ("close_own_session", True, safe_path, api),
                ("close_person_emails", True, safe_path, []),
                ("close_session", True, safe_path, api),
                ("company_sessions", True, safe_path, api),
                ("confirm_email_change", True, safe_path, api),
                ("confirm_recovery_codes", True, safe_path, api),
                ("correct_contribution", True, safe_path, api),
                ("count_assistant_withdrawals", True, safe_path, []),
                ("count_company_changes", False, safe_path, []),
                ("count_refusal", False, safe_path, []),
                ("current_rules_number", True, safe_path, []),
                ("delivery_state", False, safe_path, []),
                ("discard_business_rules", True, safe_path, api),
                ("disconnect_bling", True, safe_path, api),
                ("email_of_code", False, safe_path, []),
                ("emit_offer", True, safe_path, worker),
                ("end_bling_attempt", True, safe_path, api),
                ("end_knowledge_publication", True, safe_path, worker),
                ("end_learning_publication", True, safe_path, api),
                ("end_push_subscriptions", True, safe_path, []),
                ("end_sessions", False, safe_path, []),
                ("evaluate_alerts", True, safe_path, worker),
                ("expire_ai_usage", True, safe_path, worker),
                ("expire_conversations", True, safe_path, worker),
                ("export_contributions", True, safe_path, api),
                ("factor_state", True, safe_path, api),
                ("fail_bling_renewal", True, safe_path, both),
                ("find_bling_attempt", True, safe_path, api),
                ("find_bling_event_source", True, safe_path, api),
                ("finish_acceptance", True, safe_path, []),
                ("finish_attachment", True, safe_path, worker),
                ("finish_bling_renewal", True, safe_path, both),
                ("finish_factor_check", True, safe_path, api),
                ("finish_learning_run", True, safe_path, worker),
                ("finish_library_file", True, safe_path, worker),
                ("finish_offer_decision", True, safe_path, worker),
                ("finish_offer_push", True, safe_path, worker),
                ("finish_password_reset", True, safe_path, api),
                ("follow_bling_attempt", True, safe_path, api),
                ("forget_email_proof", False, safe_path, []),
                ("forget_learning_runs", True, safe_path, worker),
                ("forget_pos_orders", True, safe_path, worker),
                ("forget_web_searches", True, safe_path, worker),
                ("guard_extra_permissions", False, safe_path, []),
                ("hold_bling", True, safe_path, both),
                ("housekeeping", True, safe_path, worker),
                ("invitation_of_code", False, safe_path, []),
                ("invitation_state", False, safe_path, []),
                ("keep_a_unit", True, safe_path, []),
                ("keep_an_owner", True, safe_path, []),
                ("keep_contribution_history", False, safe_path, []),
                ("keep_learning_reviews", False, safe_path, []),
                ("keep_offer_versions", False, safe_path, []),
                ("keep_published_rules", False, safe_path, []),
                ("label_session", True, safe_path, api),
                ("limit_factor", False, safe_path, []),
                ("link_bling_deposit", True, safe_path, api),
                ("link_bling_person", True, safe_path, api),
                ("link_bling_store", True, safe_path, api),
                ("lock_for_change", True, safe_path, api),
                ("mark_access_change", False, safe_path, []),
                ("mark_offers_seen", True, safe_path, api),
                ("my_alerts", True, safe_path, api),
                ("needs_factor", False, safe_path, []),
                ("next_pos_version", True, safe_path, []),
                ("note_bling_call", True, safe_path, both),
                ("note_erasure", True, safe_path, []),
                ("note_listed_pos_orders", True, safe_path, worker),
                ("note_offered_item", True, safe_path, []),
                ("offer_inbox", True, safe_path, api),
                ("offer_moved", True, safe_path, []),
                ("offer_problem", True, safe_path, []),
                ("offer_reader", True, safe_path, []),
                ("offer_results", True, safe_path, api),
                ("open_knowledge_publication", True, safe_path, worker),
                ("open_learning_publication", True, safe_path, api),
                ("open_pos_claim", True, safe_path, []),
                ("open_session", True, safe_path, api),
                ("own_preferences", True, safe_path, api),
                ("own_sessions", True, safe_path, api),
                ("passages_without_meaning", True, safe_path, worker),
                ("pause_my_offers", True, safe_path, api),
                ("pause_offer_rule", True, safe_path, api),
                ("pending_email_change", True, safe_path, api),
                ("pending_factor", True, safe_path, api),
                ("pending_states", True, safe_path, api),
                ("person_choosing", True, safe_path, api),
                ("pos_coverage", True, safe_path, api),
                ("pos_feed_state", True, safe_path, api),
                ("pos_sale_places", True, safe_path, api),
                ("pos_scope", True, safe_path, api),
                ("prepare_email", True, safe_path, worker),
                ("present_computer", True, safe_path, api),
                ("proof_delivery", True, safe_path, api),
                ("proof_is_recent", False, safe_path, []),
                ("prove_email", True, safe_path, api),
                ("publish_business_rules", True, safe_path, api),
                ("publish_offer_rule", True, safe_path, api),
                ("put_library_passages", True, safe_path, []),
                ("queue_email", False, safe_path, []),
                ("queue_notice", False, safe_path, []),
                ("read_session", True, safe_path, api),
                ("receive_bling_event", True, safe_path, api),
                ("receive_offer_push", True, safe_path, api),
                ("recent_offers", True, safe_path, api),
                ("record_account_event", False, safe_path, []),
                ("record_attachment_fields", True, safe_path, worker),
                ("record_delivery", True, safe_path, worker),
                ("record_event", False, safe_path, []),
                ("record_withdrawn", False, safe_path, []),
                ("refuse_bling_authorization", True, safe_path, both),
                ("refuse_change", False, safe_path, []),
                ("refuse_password", True, safe_path, api),
                ("register_bling_event_source", True, safe_path, api),
                ("release_attachment", True, safe_path, worker),
                ("release_attempt", False, safe_path, []),
                ("release_library_file", True, safe_path, worker),
                ("remove_bling_event_source", True, safe_path, api),
                ("remove_computer", True, safe_path, api),
                ("remove_factor", True, safe_path, api),
                ("renew_recovery_codes", True, safe_path, api),
                ("replace_recovery_codes", False, safe_path, []),
                ("request_computer", True, safe_path, api),
                ("request_email_change", True, safe_path, api),
                ("request_email_proof", True, safe_path, api),
                ("request_invitation_email", True, safe_path, api),
                ("request_learning_run", True, safe_path, api),
                ("request_password_reset", True, safe_path, api),
                ("request_pos_check", True, safe_path, api),
                ("require_bling_manager", False, safe_path, []),
                ("reserve_ai_usage", True, safe_path, api),
                ("reserve_attempt", False, safe_path, []),
                ("reserve_origin", True, safe_path, api),
                ("reserve_password", False, safe_path, []),
                ("reserve_web_search", True, safe_path, api),
                ("reset_state", False, safe_path, []),
                ("resolve_bling_destination", True, safe_path, worker),
                ("review_contribution", True, safe_path, api),
                ("review_learning_pair", True, safe_path, api),
                ("revoke_sessions", True, safe_path, []),
                ("rotate_session", False, safe_path, []),
                ("sale_has_item", False, safe_path, []),
                ("sale_waits", True, safe_path, []),
                ("save_alert_rule", True, safe_path, api),
                ("save_assistant_settings", True, safe_path, api),
                ("save_bling_authorization", True, safe_path, api),
                ("save_business_rules", True, safe_path, api),
                ("save_offer_draft", True, safe_path, api),
                ("save_passage_meaning", True, safe_path, worker),
                ("save_preferences", True, safe_path, api),
                ("save_web_settings", True, safe_path, api),
                ("see_alerts", True, safe_path, api),
                ("service_health", True, safe_path, api),
                ("session_access", True, safe_path, api),
                ("session_holds", True, safe_path, api),
                ("session_is_idle", False, safe_path, []),
                ("session_step", False, safe_path, []),
                ("session_to_leave", False, safe_path, []),
                ("set_ai_warning", True, safe_path, api),
                ("set_alerts", True, safe_path, api),
                ("set_offer_mode", True, safe_path, api),
                ("set_pos_inactivity", True, safe_path, api),
                ("settle_ai_usage", True, safe_path, api),
                ("settle_bling_renewal", True, safe_path, both),
                ("settle_bling_revocation", True, safe_path, api),
                ("settle_origin", True, safe_path, api),
                ("settle_pos_order", True, safe_path, worker),
                ("settle_web_search", True, safe_path, api),
                ("show_bling_attempt", True, safe_path, api),
                ("simulate_alert_rule", True, safe_path, api),
                ("start_bling_attempt", True, safe_path, api),
                ("start_factor", True, safe_path, api),
                ("stop_alert_rule", True, safe_path, api),
                ("store_password", False, safe_path, []),
                ("submit_contribution", True, safe_path, api),
                ("subscribe_push", True, safe_path, api),
                ("suspend_password", False, safe_path, []),
                ("take_bling_turn", True, safe_path, both),
                ("take_offer_rule", True, safe_path, []),
                ("unit_bling_deposits", True, safe_path, worker),
                ("unit_bling_stores", True, safe_path, []),
                ("unlink_bling_deposit", True, safe_path, api),
                ("unlink_bling_person", True, safe_path, api),
                ("unlink_bling_store", True, safe_path, api),
                ("unsubscribe_push", True, safe_path, api),
                ("use_factor", False, safe_path, []),
                ("valid_alerts", True, safe_path, []),
                ("view_bling_attempt", True, safe_path, api),
                ("view_invitation", True, safe_path, api),
                ("view_password_reset", True, safe_path, api),
                ("withdraw_contribution", True, safe_path, api),
                ("withdraw_library_document", True, safe_path, api),
                ("works_at_unit", True, safe_path, []),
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
            "INSERT INTO company_memberships (company_id, user_id, role) "
            "VALUES (gen_random_uuid(), gen_random_uuid(), 'seller')",
            "SELECT * FROM user_credentials",
            "SELECT password_hash FROM user_credentials",
            "UPDATE user_credentials SET password_hash = 'x'",
            "SELECT * FROM password_attempts",
            "DELETE FROM password_attempts",
            "SELECT failed_attempts FROM invitations",
            "SELECT id FROM outgoing_emails",
            "SELECT theme FROM user_preferences",
            "UPDATE user_preferences SET theme = 'dark'",
            "UPDATE users SET name = 'x'",
            "UPDATE sessions SET label = 'x'",
            "UPDATE invitations SET expires_at = now()",
            "UPDATE invitations SET accepted_by = gen_random_uuid()",
            "SELECT clear_attempts('invitation', 'x@demo.example')",
            "UPDATE company_memberships SET company_id = gen_random_uuid()",
            "UPDATE company_memberships SET access_since = now()",
            "UPDATE audit_events SET outcome = 'succeeded'",
            "DELETE FROM audit_events",
            "SELECT * FROM sessions",
            "INSERT INTO sessions DEFAULT VALUES",
            "UPDATE sessions SET ended_at = NULL",
            "DELETE FROM sessions",
            "SELECT * FROM account_events",
            "INSERT INTO account_events DEFAULT VALUES",
            "UPDATE account_events SET outcome = 'succeeded'",
            "DELETE FROM account_events",
            "SELECT end_sessions(gen_random_uuid(), NULL, 'idle', 30, 60, gen_random_uuid())",
            "SELECT session_to_leave(sha256('x'))",
            "SELECT record_account_event(gen_random_uuid(), 'x', 'x', NULL, gen_random_uuid())",
            "ALTER TABLE units DISABLE ROW LEVEL SECURITY",
            "DROP POLICY current_company ON units",
            "UPDATE bling_connections SET status = 'active'",
            "DELETE FROM bling_credentials",
            "SELECT id FROM bling_attempts",
            "SELECT require_bling_manager()",
            "SELECT * FROM bling_turns",
            "DELETE FROM bling_turns",
            "UPDATE bling_health SET failure = NULL",
            "SELECT bling_turn_keys(gen_random_uuid(), 'bling_mcp')",
            "SELECT token_hash FROM computers",
            "UPDATE computers SET ended_at = now()",
            "DELETE FROM bling_store_links",
            "INSERT INTO bling_person_links DEFAULT VALUES",
            "SELECT works_at_unit(gen_random_uuid(), gen_random_uuid(), gen_random_uuid())",
            "SELECT * FROM resolve_bling_destination(gen_random_uuid(), 'bling_mcp', 1, '1', '1', NULL, 30, 60)",
        )

    def test_worker_cannot_read_people(self):
        self.refused(
            WorkerDatabase,
            "SELECT * FROM users",
            "SELECT * FROM sessions",
            "SELECT * FROM account_events",
            "SELECT * FROM pos_orders",
            "SELECT * FROM bling_store_links",
            "SELECT * FROM bling_health",
            "SELECT * FROM bling_turns",
            "SELECT id FROM computers",
            "SELECT * FROM read_session(sha256('x'), false, 30, 60)",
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
