"""Real PostgreSQL migration acceptance, using ONLY a disposable loopback DB.

Minimal auth/storage/catalog stubs model the three copied SQL files' platform
dependencies. They do not replace FinBot's full Supabase acceptance suite.
"""


import psycopg
import pytest

from deploy.personal import migrate
from tests.support import postgres_fixtures
from tests.support.migration_helpers import SOURCE, add_file, bundle
from tests.support.postgres_fixtures import (
    bootstrap_platform as bootstrap_platform,
    cluster as cluster,
    disposable_database as disposable_database,
)

pytestmark = [pytest.mark.integration, pytest.mark.postgres]


@pytest.fixture
def baseline_database(cluster):
    yield from postgres_fixtures.database.__wrapped__(cluster)


@pytest.fixture
def database(baseline_database):
    conn, _ = baseline_database
    for filename in ("20261102000000_multi_user_provider_connections.sql",
                     "20261219000000_central_memory.sql"):
        conn.execute((SOURCE.parent / "transitions" / filename).read_text(), prepare=False)
    conn.execute("DROP TABLE analysis_backend.schema_revision")
    return baseline_database


def test_historical_baseline_is_checked_read_only_and_adopted_once(database):
    conn, _ = database
    files = [m for m in migrate.load(SOURCE) if m.baseline]
    result = migrate.run(conn, files)
    assert result == {"status": "checked", "baseline_verified": 3, "pending": [], "applied": 0}
    assert conn.execute("SELECT to_regclass(%s)", (migrate.LEDGER,)).fetchone()[0] is None
    assert migrate.run(conn, files, apply=True)["applied"] == 0
    assert migrate.run(conn, files, apply=True)["applied"] == 0
    assert conn.execute(f"SELECT count(*) FROM {migrate.LEDGER}").fetchone()[0] == 3
    assert conn.execute(f"SELECT count(*) FROM {migrate.HISTORY}").fetchone()[0] == 3
    for role in ("anon", "authenticated", "lucrari_analysis_backend"):
        assert not conn.execute("SELECT has_schema_privilege(%s,'tradingagents_deploy','USAGE')", (role,)).fetchone()[0]


def test_missing_or_renamed_baseline_stops_without_creating_ledger(database):
    conn, _ = database
    conn.execute(f"DELETE FROM {migrate.HISTORY} WHERE version='20261024000000'")
    with pytest.raises(ValueError, match="baseline"):
        migrate.run(conn, migrate.load(SOURCE), apply=True)
    assert conn.execute("SELECT to_regclass(%s)", (migrate.LEDGER,)).fetchone()[0] is None


def test_new_column_history_and_checksum_commit_together_and_reruns_skip(database, tmp_path):
    conn, _ = database
    files = add_file(bundle(tmp_path), "BEGIN; ALTER TABLE analysis_backend.jobs ADD COLUMN note text; COMMIT;")
    assert migrate.run(conn, files)["pending"] == ["20261030000000"]
    assert migrate.run(conn, files, apply=True)["applied"] == 1
    assert conn.execute("SELECT note,status FROM analysis_backend.jobs").fetchall() == []
    row = conn.execute(f"SELECT name,sha256 FROM {migrate.LEDGER} WHERE version=%s", (files[-1].version,)).fetchone()
    assert row == (files[-1].name, files[-1].checksum)
    assert conn.execute(f"SELECT name FROM {migrate.HISTORY} WHERE version=%s", (files[-1].version,)).fetchone()[0] == files[-1].name
    assert migrate.run(conn, files, apply=True)["applied"] == 0


def test_later_sql_error_rolls_back_whole_batch_and_all_metadata(database, tmp_path):
    conn, _ = database
    root = bundle(tmp_path)
    add_file(root, "ALTER TABLE analysis_backend.jobs ADD COLUMN note text;")
    files = add_file(root, "ALTER TABLE analysis_backend.jobs ADD COLUMN status text;", "20261030000001_invalid_column.sql")
    with pytest.raises(psycopg.errors.DuplicateColumn):
        migrate.run(conn, files, apply=True)
    assert conn.execute("SELECT 1 FROM information_schema.columns WHERE table_schema='analysis_backend' AND table_name='jobs' AND column_name='note'").fetchone() is None
    assert conn.execute(f"SELECT count(*) FROM {migrate.HISTORY}").fetchone()[0] == 3
    assert conn.execute("SELECT to_regclass(%s)", (migrate.LEDGER,)).fetchone()[0] is None


def test_concurrent_migration_fails_without_waiting_or_changing_database(database):
    conn, dsn = database
    with psycopg.connect(dsn, autocommit=True) as other, other.transaction():
        other.execute("SELECT pg_advisory_xact_lock(%s)", (migrate.LOCK_ID,))
        with pytest.raises(ValueError, match="Another"):
            migrate.run(conn, migrate.load(SOURCE), apply=True)
    assert conn.execute("SELECT to_regclass(%s)", (migrate.LEDGER,)).fetchone()[0] is None


def test_new_table_without_rls_is_rolled_back(database, tmp_path):
    conn, _ = database
    files = add_file(bundle(tmp_path), "CREATE TABLE analysis_backend.extra(id uuid PRIMARY KEY);")
    with pytest.raises(ValueError, match="RLS"):
        migrate.run(conn, files, apply=True)
    assert conn.execute("SELECT to_regclass('analysis_backend.extra')").fetchone()[0] is None


def test_new_table_requires_backend_only_policy_and_grants(database, tmp_path):
    conn, _ = database
    files = add_file(bundle(tmp_path), """CREATE TABLE analysis_backend.extra(id uuid PRIMARY KEY);
        ALTER TABLE analysis_backend.extra ENABLE ROW LEVEL SECURITY;
        CREATE POLICY backend_extra ON analysis_backend.extra TO lucrari_analysis_backend USING (true) WITH CHECK (true);
        GRANT SELECT,INSERT,UPDATE,DELETE ON analysis_backend.extra TO lucrari_analysis_backend;""")
    assert migrate.run(conn, files, apply=True)["applied"] == 1
    with conn.transaction():
        conn.execute("SET LOCAL ROLE lucrari_analysis_backend")
        conn.execute("INSERT INTO analysis_backend.extra VALUES (gen_random_uuid())")
        assert conn.execute("SELECT count(*) FROM analysis_backend.extra").fetchone()[0] == 1
    with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
        conn.execute("SET LOCAL ROLE authenticated")
        conn.execute("SELECT * FROM analysis_backend.extra")


def test_history_drift_and_changed_applied_checksum_block_next_deploy(database):
    conn, _ = database
    files = migrate.load(SOURCE)
    migrate.run(conn, files, apply=True)
    conn.execute(f"UPDATE {migrate.LEDGER} SET sha256=%s WHERE version=%s", ("0" * 64, files[0].version))
    with pytest.raises(ValueError, match="changed"):
        migrate.run(conn, files, apply=True)


def test_actual_production_bundle_applies_cleanly_on_historical_baseline(database):
    conn, _ = database
    files = migrate.load(SOURCE)
    expected = sum(not m.baseline for m in files)
    assert migrate.run(conn, files, apply=True)["applied"] == expected
    assert migrate.run(conn, files, apply=True)["applied"] == 0
    assert conn.execute(f"SELECT count(*) FROM {migrate.LEDGER}").fetchone()[0] == len(files)


def test_consolidated_baseline_requires_legacy_ledger_and_live_columns(database):
    conn, _ = database
    files = [m for m in migrate.load(SOURCE) if m.baseline]
    migrate.run(conn, files, apply=True)
    conn.execute('DELETE FROM supabase_migrations.schema_migrations')
    conn.execute('INSERT INTO supabase_migrations.schema_migrations(version,name) VALUES (%s,%s)',
                 migrate.CONSOLIDATED_BASELINE)
    assert migrate.run(conn, files)["status"] == "checked"
    conn.execute("ALTER TABLE analysis_backend.memory DROP COLUMN asset_type")
    with pytest.raises(psycopg.errors.UndefinedColumn):
        migrate.run(conn, files)


def test_legacy_connections_block_check(baseline_database):
    conn, _ = baseline_database
    with pytest.raises(psycopg.errors.UndefinedColumn):
        migrate.run(conn, migrate.load(SOURCE))


def test_schema_failure_rolls_back_pending_sql_and_metadata(database, tmp_path):
    conn, _ = database
    conn.execute("ALTER TABLE analysis_backend.job_model_bindings RENAME TO missing_bindings")
    files = add_file(bundle(tmp_path), "ALTER TABLE analysis_backend.jobs ADD COLUMN note text;")
    with pytest.raises(psycopg.errors.UndefinedTable):
        migrate.run(conn, files, apply=True)
    with pytest.raises(psycopg.errors.UndefinedColumn):
        conn.execute("SELECT note FROM analysis_backend.jobs")
    assert conn.execute(f"SELECT count(*) FROM {migrate.HISTORY}").fetchone() == (3,)
    assert conn.execute("SELECT to_regclass(%s)", (migrate.LEDGER,)).fetchone() == (None,)
