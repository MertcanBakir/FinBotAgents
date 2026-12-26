"""Check transaction ordering and refusal paths without a PostgreSQL listener."""

import json
import sys
from unittest.mock import MagicMock

import pytest

from deploy.personal import migrate
from finbotagents.service.backend import runtime
from tests.support.backend_settings import settings
from tests.support.migration_helpers import SOURCE, add_file, bundle


def baseline_history():
    return [(m.version, m.name) for m in migrate.load(SOURCE) if m.baseline]


@pytest.fixture
def conn():
    db = MagicMock()
    db.execute.return_value.fetchone.return_value = (True,)
    return db


@pytest.mark.parametrize(
    "flags,error", [([False], "Another"), ([True, False], "history is missing")]
)
def test_migration_preconditions(conn, flags, error):
    conn.execute.return_value.fetchone.side_effect = [(v,) for v in flags]
    with pytest.raises(ValueError, match=error):
        migrate.run(conn, [], apply=True)
    assert not any("CREATE" in c.args[0] for c in conn.execute.call_args_list)


@pytest.mark.parametrize(
    "apply,exists,unsafe", [(False, False, False), (True, True, False), (True, False, True)]
)
def test_batch_order(conn, tmp_path, apply, exists, unsafe):
    files = add_file(bundle(tmp_path), "ALTER TABLE analysis_backend.jobs ADD COLUMN note text;")
    cursor = conn.execute.return_value
    cursor.fetchone.side_effect = [(True,), (True,), (exists,)]
    cursor.fetchall.side_effect = [baseline_history(), [("exposed",)] if unsafe else []]
    cursor.__iter__.return_value = [(m.version, m.name, m.checksum) for m in files if m.baseline]
    if unsafe:
        with pytest.raises(ValueError, match="RLS"):
            migrate.run(conn, files, apply=True)
        assert not any(
            f"INSERT INTO {migrate.LEDGER}" in c.args[0] for c in conn.execute.call_args_list
        )
        return
    result = migrate.run(conn, files, apply=apply)
    assert result["applied"] == int(apply)
    assert result["pending"] == [files[-1].version]
    sql = [c.args[0] for c in conn.execute.call_args_list]
    if apply:
        assert sql.index(files[-1].statements[0]) < next(
            i for i, q in enumerate(sql) if q.startswith("INSERT")
        )
        assert sum(q.startswith(f"INSERT INTO {migrate.LEDGER}") for q in sql) == 1
    else:
        assert "READ ONLY" in sql[0] and not any(q.startswith("INSERT") for q in sql)


@pytest.mark.parametrize(
    "pending,apply", [(False, False), (False, True), (True, True), (True, False)]
)
def test_schema_check_runs_on_resulting_schema(conn, monkeypatch, pending, apply):
    files = migrate.load(SOURCE)
    conn.execute.return_value.fetchall.side_effect = [baseline_history(), []]
    monkeypatch.setattr(migrate, "plan", lambda *_: files[:1] if pending else [])
    validate = MagicMock()
    monkeypatch.setattr(migrate, "validate_database_schema", validate)
    migrate.run(conn, files, apply=apply)
    assert validate.call_count == int(apply or not pending)


@pytest.mark.parametrize("mode", ["--validate", "--check", "--apply"])
def test_migration_entrypoint(conn, mode, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["migrate", "--directory", str(SOURCE), mode])
    monkeypatch.setattr(runtime, "settings_from_env", settings)
    connect = MagicMock()
    connect.return_value.__enter__.return_value = conn
    monkeypatch.setattr(migrate.psycopg, "connect", connect)
    conn.execute.return_value.fetchone.side_effect = [(True,), (True,), (False,)]
    conn.execute.return_value.fetchall.side_effect = [baseline_history(), []]
    migrate.main()
    assert (
        json.loads(capsys.readouterr().out)["status"]
        == {"--check": "checked", "--apply": "migrated", "--validate": "validated"}[mode]
    )
    assert connect.called == (mode != "--validate")


def test_remote_connection_without_verified_tls_never_opens(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["migrate", "--directory", str(SOURCE), "--apply"])
    monkeypatch.setattr(
        runtime,
        "settings_from_env",
        lambda: settings(database_url="postgresql://private.example/db"),
    )
    connect = MagicMock()
    monkeypatch.setattr(migrate.psycopg, "connect", connect)
    with pytest.raises(SystemExit):
        migrate.main()
    connect.assert_not_called()
    output = capsys.readouterr().out
    assert "private.example" not in output and json.loads(output)["status"] == "failed"
