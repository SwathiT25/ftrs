"""Tests for social and news migration SQL files.

Verifies:
- Non-destructive migrations (no DROP, no TRUNCATE)
- IF NOT EXISTS pattern for idempotency
- Table structure and column names
- Table-level composite FKs (FOREIGN KEY (session_id, turn_id))
- Session FKs preserved with ON DELETE CASCADE
- UNIQUE (session_id, sequence) on turns tables
- Timestamps included
- Indexes present
- No single-column turn_id-only REFERENCES
"""

import os
import re

import pytest


def _read_sql(filename: str) -> str:
    base = os.path.join(os.path.dirname(__file__), "..", "..")
    path = os.path.join(base, filename)
    with open(path, "r") as f:
        return f.read()


def _strip_sql_comments(sql: str) -> str:
    """Return only non-comment SQL lines (strip -- style comments)."""
    lines = []
    for line in sql.splitlines():
        # Remove inline -- comments but keep -- inside strings (unlikely in migrations).
        stripped = re.sub(r"--.*$", "", line)
        lines.append(stripped)
    return "\n".join(lines)


# ----------------------------------------------------------------------- #
# Social migration
# ----------------------------------------------------------------------- #


class TestSocialMigrationSchema:
    """Validate the social migration SQL structure."""

    @pytest.fixture(autouse=True)
    def _load_sql(self):
        self.sql = _read_sql("backend/app/migrations/social_history.sql")

    # --- Transaction boundary ---

    def test_starts_transaction(self):
        assert "BEGIN;" in self.sql

    def test_ends_transaction(self):
        assert "COMMIT;" in self.sql

    # --- Idempotent ---

    def test_idempotent_no_drop(self):
        """No DROP/TRUNCATE in actual SQL statements (not comments)."""
        code = _strip_sql_comments(self.sql)
        assert "DROP TABLE" not in code
        assert "TRUNCATE" not in code

    def test_creates_with_if_not_exists(self):
        assert "CREATE TABLE IF NOT EXISTS" in self.sql

    # --- Sessions table ---

    def test_social_sessions_table(self):
        assert re.search(r"session_id\s+TEXT\s+PRIMARY\s+KEY", self.sql)
        assert "created_at" in self.sql
        assert "updated_at" in self.sql

    # --- Turns table (ONE ROW PER LOGICAL REQUEST) ---

    def test_social_turns_table_exists(self):
        assert "CREATE TABLE IF NOT EXISTS social_turns" in self.sql

    def test_social_turns_columns(self):
        for col in (
            "turn_id",
            "session_id",
            "sequence",
            "user_message",
            "assistant_message",
            "success",
            "failed_stage",
            "error_text",
            "error_id",
            "run_stats",
        ):
            assert col in self.sql, f"Missing column: {col}"

    def test_social_turns_primary_key(self):
        assert "PRIMARY KEY (session_id, turn_id)" in self.sql

    def test_social_turns_unique_sequence(self):
        assert "UNIQUE (session_id, sequence)" in self.sql

    # --- Session FK on turns (table-level) ---

    def test_social_turns_fk_to_sessions(self):
        assert "FOREIGN KEY (session_id)" in self.sql
        assert "REFERENCES social_sessions(session_id)" in self.sql
        assert "ON DELETE CASCADE" in self.sql

    # --- Turn outcomes (table-level composite FKs) ---

    def test_social_turn_outcomes_table(self):
        assert "CREATE TABLE IF NOT EXISTS social_turn_outcomes" in self.sql
        for col in (
            "id",
            "session_id",
            "turn_id",
            "success",
            "answer",
            "error",
            "error_id",
            "elapsed_seconds",
            "stage",
            "run_stats",
            "volume_trend",
        ):
            assert col in self.sql, f"Missing column in outcomes: {col}"

    def test_social_outcomes_composite_fk_to_turns(self):
        """social_turn_outcomes FK targets social_turns(session_id, turn_id)."""
        assert "FOREIGN KEY (session_id, turn_id)" in self.sql
        assert "REFERENCES social_turns(session_id, turn_id)" in self.sql

    def test_social_outcomes_session_fk(self):
        assert "FOREIGN KEY (session_id)" in self.sql
        assert "REFERENCES social_sessions(session_id)" in self.sql

    # --- Citations ---

    def test_social_citations_table(self):
        assert "CREATE TABLE IF NOT EXISTS social_citations" in self.sql
        for col in (
            "id",
            "session_id",
            "turn_id",
            "citation_id",
            "url",
            "title",
            "snippet",
            "platform",
        ):
            assert col in self.sql, f"Missing column: {col}"

    def test_social_citations_composite_fk_to_turns(self):
        assert "FOREIGN KEY (session_id, turn_id)" in self.sql
        assert "REFERENCES social_turns(session_id, turn_id)" in self.sql

    def test_social_citations_session_fk(self):
        assert "REFERENCES social_sessions(session_id)" in self.sql

    # --- Notable quotes ---

    def test_social_notable_quotes_table(self):
        assert "CREATE TABLE IF NOT EXISTS social_notable_quotes" in self.sql
        assert "quote" in self.sql
        assert "reason" in self.sql

    def test_social_quotes_composite_fk_to_turns(self):
        assert "FOREIGN KEY (session_id, turn_id)" in self.sql
        assert "REFERENCES social_turns(session_id, turn_id)" in self.sql

    def test_social_quotes_session_fk(self):
        assert "REFERENCES social_sessions(session_id)" in self.sql

    # --- Indexes ---

    def test_social_turns_indexes(self):
        assert "social_turns_session_seq" in self.sql
        assert "social_turns_session_ok" in self.sql

    def test_social_outcomes_index(self):
        assert "social_turn_outcomes_session" in self.sql

    def test_social_citations_index(self):
        assert "social_citations_turn" in self.sql

    def test_social_quotes_index(self):
        assert "social_notable_quotes_turn" in self.sql

    # --- No single-column turn_id-only REFERENCES ---

    def test_no_turn_id_only_fk(self):
        """No REFERENCES _turns(turn_id) — must be composite."""
        assert "REFERENCES social_turns(turn_id)" not in self.sql


# ----------------------------------------------------------------------- #
# News migration
# ----------------------------------------------------------------------- #


class TestNewsMigrationSchema:
    """Validate the news migration SQL structure."""

    @pytest.fixture(autouse=True)
    def _load_sql(self):
        self.sql = _read_sql("backend/news_backend/migrations/news_history.sql")

    # --- Transaction boundary ---

    def test_starts_transaction(self):
        assert "BEGIN;" in self.sql

    def test_ends_transaction(self):
        assert "COMMIT;" in self.sql

    # --- Idempotent ---

    def test_idempotent_no_drop(self):
        """No DROP/TRUNCATE in actual SQL statements (not comments)."""
        code = _strip_sql_comments(self.sql)
        assert "DROP TABLE" not in code
        assert "TRUNCATE" not in code

    def test_creates_with_if_not_exists(self):
        assert "CREATE TABLE IF NOT EXISTS" in self.sql

    # --- Sessions ---

    def test_news_sessions_table(self):
        assert re.search(r"session_id\s+TEXT\s+PRIMARY\s+KEY", self.sql)

    # --- Turns ---

    def test_news_turns_table(self):
        assert "CREATE TABLE IF NOT EXISTS news_turns" in self.sql

    def test_news_turns_columns(self):
        for col in (
            "turn_id",
            "session_id",
            "sequence",
            "submitted_query",
            "resolved_query",
            "answer_outline",
            "follow_up_hooks",
            "source_refs_conversation_reference_only",
            "answer_markdown",
            "ok",
            "failed_stage",
            "error_text",
            "error_id",
            "elapsed_ms",
        ):
            assert col in self.sql, f"Missing column: {col}"

    def test_news_turns_primary_key(self):
        assert "PRIMARY KEY (session_id, turn_id)" in self.sql

    def test_news_turns_unique_sequence(self):
        assert "UNIQUE (session_id, sequence)" in self.sql

    def test_news_turns_text_arrays(self):
        assert "TEXT[]" in self.sql

    def test_news_turns_jsonb(self):
        assert "JSONB NOT NULL DEFAULT" in self.sql

    def test_news_turns_composite_fk_to_sessions(self):
        assert "FOREIGN KEY (session_id)" in self.sql
        assert "REFERENCES news_sessions(session_id)" in self.sql
        assert "ON DELETE CASCADE" in self.sql

    # --- Citations ---

    def test_news_citations_table(self):
        assert "CREATE TABLE IF NOT EXISTS news_citations" in self.sql
        for col in ("id", "session_id", "turn_id", "citation_id", "url", "title", "snippet"):
            assert col in self.sql, f"Missing column: {col}"

    def test_news_citations_composite_fk_to_turns(self):
        assert "FOREIGN KEY (session_id, turn_id)" in self.sql
        assert "REFERENCES news_turns(session_id, turn_id)" in self.sql

    def test_news_citations_session_fk(self):
        assert "REFERENCES news_sessions(session_id)" in self.sql

    # --- Outcomes ---

    def test_news_turn_outcomes_table(self):
        assert "CREATE TABLE IF NOT EXISTS news_turn_outcomes" in self.sql
        for col in (
            "id",
            "session_id",
            "turn_id",
            "success",
            "answer",
            "error",
            "error_id",
            "elapsed_ms",
            "failed_stage",
        ):
            assert col in self.sql, f"Missing column: {col}"

    def test_news_outcomes_composite_fk_to_turns(self):
        assert "FOREIGN KEY (session_id, turn_id)" in self.sql
        assert "REFERENCES news_turns(session_id, turn_id)" in self.sql

    def test_news_outcomes_session_fk(self):
        assert "FOREIGN KEY (session_id)" in self.sql
        assert "REFERENCES news_sessions(session_id)" in self.sql

    # --- Indexes ---

    def test_news_turns_indexes(self):
        assert "news_turns_session_seq" in self.sql
        assert "news_turns_session_ok" in self.sql

    def test_news_citations_index(self):
        assert "news_citations_turn" in self.sql

    def test_news_outcomes_index(self):
        assert "news_turn_outcomes_session" in self.sql

    # --- No single-column turn_id-only REFERENCES ---

    def test_no_turn_id_only_fk(self):
        assert "REFERENCES news_turns(turn_id)" not in self.sql

# ----------------------------------------------------------------------- #
# Application users migration
# ----------------------------------------------------------------------- #


class TestAppUsersMigrationSchema:
    """Validate the app_users migration SQL structure."""

    @pytest.fixture(autouse=True)
    def _load_sql(self):
        self.sql = _read_sql("backend/news_backend/migrations/app_users.sql")

    # --- Transaction boundary ---

    def test_starts_transaction(self):
        assert "BEGIN;" in self.sql

    def test_ends_transaction(self):
        assert "COMMIT;" in self.sql

    # --- Idempotent ---

    def test_idempotent_no_drop(self):
        code = _strip_sql_comments(self.sql)
        assert "DROP TABLE" not in code
        assert "TRUNCATE" not in code

    def test_creates_with_if_not_exists(self):
        assert "CREATE TABLE IF NOT EXISTS app_users" in self.sql

    # --- Columns ---

    def test_app_users_columns(self):
        for col in (
            "id",
            "username",
            "full_name",
            "password_hash",
            "role",
            "is_active",
            "created_at",
            "updated_at",
        ):
            assert col in self.sql, f"missing column: {col}"

    def test_surrogate_key_is_bigserial(self):
        """Repo convention: BIGSERIAL surrogate keys, never uuid columns."""
        assert re.search(r"id\s+BIGSERIAL\s+PRIMARY\s+KEY", self.sql)

    def test_no_uuid_columns(self):
        code = _strip_sql_comments(self.sql)
        assert "UUID" not in code.upper()

    def test_timestamps_are_timestamptz_defaulted(self):
        code = _strip_sql_comments(self.sql)
        assert code.count("TIMESTAMPTZ NOT NULL DEFAULT now()") == 2

    # --- Constraints ---

    def test_username_is_unique(self):
        assert re.search(r"UNIQUE\s*\(\s*username\s*\)", self.sql)

    def test_role_check_allows_only_admin_and_user(self):
        assert re.search(
            r"CHECK\s*\(\s*role\s+IN\s*\(\s*'admin'\s*,\s*'user'\s*\)\s*\)",
            self.sql,
        )

    def test_role_defaults_to_user(self):
        """A row created without an explicit role must not become an admin."""
        assert re.search(r"role\s+TEXT\s+NOT NULL\s+DEFAULT\s+'user'", self.sql)

    # --- No plaintext password column ---

    def test_no_plaintext_password_column(self):
        """Only the hash is ever stored; guard against a `password` column."""
        code = _strip_sql_comments(self.sql)
        assert not re.search(r"^\s*password\s+TEXT", code, re.MULTILINE)

    # --- Indexes ---

    def test_app_users_index(self):
        assert "app_users_role_active" in self.sql

    def test_index_name_has_no_idx_prefix(self):
        """Repo convention: indexes are named <table>_<cols>, not idx_*."""
        assert "idx_" not in self.sql


# ----------------------------------------------------------------------- #
# Login sessions migration (live-user tracking)
# ----------------------------------------------------------------------- #


class TestLoginSessionsMigrationSchema:
    """Validate the login_sessions migration SQL structure."""

    @pytest.fixture(autouse=True)
    def _load_sql(self):
        self.sql = _read_sql("backend/news_backend/migrations/login_sessions.sql")

    # --- Transaction boundary ---

    def test_starts_transaction(self):
        assert "BEGIN;" in self.sql

    def test_ends_transaction(self):
        assert "COMMIT;" in self.sql

    # --- Idempotent ---

    def test_idempotent_no_drop(self):
        code = _strip_sql_comments(self.sql)
        assert "DROP TABLE" not in code
        assert "TRUNCATE" not in code

    def test_creates_with_if_not_exists(self):
        assert "CREATE TABLE IF NOT EXISTS login_sessions" in self.sql
        assert "CREATE TABLE IF NOT EXISTS module_activity" in self.sql

    def test_new_columns_added_with_if_not_exists(self):
        """current_module/current_path/module_updated_at are ALTER TABLE ADD
        COLUMN IF NOT EXISTS, not part of the CREATE TABLE -- this table may
        already have rows in some deployments by the time these were added."""
        code = _strip_sql_comments(self.sql)
        assert code.count("ADD COLUMN IF NOT EXISTS") == 3

    # --- Columns ---

    def test_login_sessions_columns(self):
        for col in (
            "id",
            "user_id",
            "jti",
            "ip_address",
            "user_agent",
            "login_at",
            "last_seen_at",
            "logged_out_at",
            "expires_at",
        ):
            assert col in self.sql, f"missing column: {col}"

    def test_surrogate_key_is_bigserial(self):
        assert re.search(r"id\s+BIGSERIAL\s+PRIMARY\s+KEY", self.sql)

    def test_jti_is_unique(self):
        assert "CONSTRAINT uq_login_sessions_jti UNIQUE (jti)" in self.sql

    def test_timestamps_are_timestamptz(self):
        assert "login_at      TIMESTAMPTZ" in self.sql
        assert "last_seen_at  TIMESTAMPTZ" in self.sql
        assert "logged_out_at TIMESTAMPTZ" in self.sql
        assert "expires_at    TIMESTAMPTZ" in self.sql

    # --- FK cascade ---

    def test_login_sessions_fk_cascades_to_app_users(self):
        assert "REFERENCES app_users(id) ON DELETE CASCADE" in self.sql

    def test_module_activity_fks_cascade(self):
        assert "REFERENCES login_sessions(id) ON DELETE CASCADE" in self.sql
        code = _strip_sql_comments(self.sql)
        # login_sessions.user_id, module_activity.session_id, module_activity.user_id
        assert code.count("ON DELETE CASCADE") == 3

    # --- Indexes ---

    def test_login_sessions_indexes(self):
        assert "login_sessions_user_open" in self.sql
        assert "login_sessions_last_seen" in self.sql
        assert "login_sessions_login_at" in self.sql

    def test_module_activity_index(self):
        assert "module_activity_visited_at" in self.sql

    def test_index_name_has_no_idx_prefix(self):
        assert "idx_" not in self.sql


# ----------------------------------------------------------------------- #
# Alert Sessions migration
# ----------------------------------------------------------------------- #


class TestAlertSessionsMigrationSchema:
    """Validate the alert_sessions_schema migration SQL structure."""

    @pytest.fixture(autouse=True)
    def _load_sql(self):
        self.sql = _read_sql("backend/summarizer_backend/migrations/alert_sessions_schema.sql")

    # --- Transaction boundary ---

    def test_starts_transaction(self):
        assert "BEGIN;" in self.sql

    def test_ends_transaction(self):
        assert "COMMIT;" in self.sql

    # --- Idempotent ---

    def test_idempotent_no_drop(self):
        code = _strip_sql_comments(self.sql)
        assert "DROP TABLE" not in code
        assert "TRUNCATE" not in code

    def test_creates_every_table_with_if_not_exists(self):
        for table in (
            "taxonomy_domains", "taxonomy_categories", "taxonomy_topics",
            "alert_sessions", "alert_session_domains", "alert_session_categories",
            "alert_session_topics", "alert_session_recipients", "alert_session_runs",
            "alert_session_run_articles", "alert_session_run_deliveries",
        ):
            assert f"CREATE TABLE IF NOT EXISTS {table}" in self.sql, f"missing table: {table}"

    # --- No comma-separated columns (requirement #7): every many-to-many is its own join
    # table with a real PRIMARY KEY over both sides, not a TEXT[]/TEXT column on the parent. ---

    def test_no_array_columns_on_join_tables(self):
        for table_block_start in (
            "CREATE TABLE IF NOT EXISTS alert_session_domains",
            "CREATE TABLE IF NOT EXISTS alert_session_categories",
            "CREATE TABLE IF NOT EXISTS alert_session_topics",
            "CREATE TABLE IF NOT EXISTS alert_session_recipients",
        ):
            start = self.sql.index(table_block_start)
            block = self.sql[start:self.sql.index(");", start)]
            assert "[]" not in block, f"join table block should have no array columns: {block!r}"

    def test_session_domains_categories_topics_recipients_are_join_tables(self):
        assert "PRIMARY KEY (session_id, domain_code)" in self.sql
        assert "PRIMARY KEY (session_id, category_code)" in self.sql
        assert "PRIMARY KEY (session_id, topic_code)" in self.sql
        assert "PRIMARY KEY (session_id, email)" in self.sql

    # --- Alert sessions' own columns ---

    def test_alert_sessions_interval_hours_capped_to_four_presets(self):
        assert "interval_hours IN (6, 8, 12, 24)" in self.sql

    def test_alert_sessions_status_enum(self):
        assert "status IN ('active', 'paused', 'deleted')" in self.sql

    def test_alert_sessions_created_by_is_restrict_not_cascade(self):
        assert "REFERENCES app_users(id) ON DELETE RESTRICT" in self.sql

    def test_alert_sessions_watermark_column(self):
        assert "last_window_end TIMESTAMPTZ" in self.sql

    # --- Alert runs: window columns, snapshot, and the duplicate-processing guard ---

    def test_alert_session_runs_window_columns(self):
        assert "window_start       TIMESTAMPTZ NOT NULL" in self.sql
        assert "window_end         TIMESTAMPTZ NOT NULL" in self.sql

    def test_alert_session_runs_config_snapshot_is_jsonb_not_null(self):
        assert "config_snapshot    JSONB NOT NULL" in self.sql

    def test_alert_session_runs_status_enum(self):
        assert "status IN ('sent', 'partial', 'failed', 'no_results')" in self.sql

    def test_alert_session_runs_restrict_not_cascade_from_session(self):
        """A hard DELETE FROM alert_sessions must never be able to silently take its runs with
        it -- requirement #5's historical-preservation guarantee, enforced at the DB level, not
        just by the API only ever soft-deleting."""
        assert "REFERENCES alert_sessions(id) ON DELETE RESTRICT" in self.sql

    def test_duplicate_processing_guard_is_partial_unique_index(self):
        assert "CREATE UNIQUE INDEX IF NOT EXISTS alert_session_runs_window_unique" in self.sql
        assert "ON alert_session_runs(session_id, window_start, window_end)" in self.sql
        assert "WHERE status <> 'failed'" in self.sql

    def test_run_articles_and_deliveries_cascade_from_run(self):
        code = _strip_sql_comments(self.sql)
        # alert_session_run_articles.run_id, alert_session_run_deliveries.run_id both cascade --
        # deleting a run (never done by the API, but this is the correct FK semantics either way)
        # should not orphan its own child rows.
        assert code.count("REFERENCES alert_session_runs(id) ON DELETE CASCADE") == 2

    def test_index_name_has_no_idx_prefix(self):
        assert "idx_" not in self.sql
