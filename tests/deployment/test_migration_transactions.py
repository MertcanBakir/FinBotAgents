"""Check transaction ordering and refusal paths without a PostgreSQL listener."""

import json
import sys
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from deploy.personal import migrate
from deploy.transitions import reset_provider_backend as reset
from finbotagents.service.backend import runtime
from finbotagents.service.backend.storage import ReportStorage
from tests.support.backend_settings import settings
from tests.support.migration_helpers import SOURCE, add_file, bundle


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
    cursor.fetchall.side_effect = [list(reset.BASELINE.items()), [("exposed",)] if unsafe else []]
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
    conn.execute.return_value.fetchall.side_effect = [list(reset.BASELINE.items()), []]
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
    conn.execute.return_value.fetchall.side_effect = [list(reset.BASELINE.items()), []]
    migrate.main()
    assert (
        json.loads(capsys.readouterr().out)["status"]
        == {"--check": "checked", "--apply": "migrated", "--validate": "validated"}[mode]
    )
    assert connect.called == (mode != "--validate")


@pytest.mark.parametrize("module", [migrate, reset])
def test_remote_connection_without_verified_tls_never_opens(module, monkeypatch, capsys):
    monkeypatch.setattr(
        sys,
        "argv",
        ["reset"] if module is reset else ["migrate", "--directory", str(SOURCE), "--apply"],
    )
    monkeypatch.setattr(
        reset if module is reset else runtime,
        "settings_from_env",
        lambda: settings(database_url="postgresql://private.example/db"),
    )
    connect = MagicMock()
    monkeypatch.setattr(module.psycopg, "connect", connect)
    if module is reset:
        assert reset.main() == 1
    else:
        with pytest.raises(SystemExit):
            migrate.main()
    connect.assert_not_called()
    output = capsys.readouterr().out
    assert "private.example" not in output and json.loads(output)["status"] == "failed"


@pytest.mark.parametrize(
    "bindings,history,active,error",
    [(True, {}, 0, "already"), (None, {}, 0, "history"), (None, reset.BASELINE, 1, "drained")],
)
def test_snapshot_refuses_unsafe_reset(conn, bindings, history, active, error):
    conn.execute.return_value.fetchone.side_effect = [(bindings,), (active,)]
    conn.execute.return_value.fetchall.return_value = list(history.items())
    with pytest.raises(ValueError, match=error):
        reset.snapshot(conn, settings())


def test_snapshot_deduplicates_storage_and_jobs(conn):
    path = ReportStorage.path(uuid4(), uuid4(), uuid4())
    cursor = conn.execute.return_value
    cursor.fetchone.side_effect = [(None,), (0,), *((1,),) * 4]
    cursor.fetchall.side_effect = [list(reset.BASELINE.items()), [(1, path), (2, None)]]
    cursor.__iter__.side_effect = [iter([(path,)]), iter([(123,)])]
    result, paths = reset.snapshot(conn, settings())
    assert paths == [path] and result["report_objects"] == 1 and len(result["plan_hash"]) == 64


@pytest.mark.parametrize(
    "case,error",
    [
        ("locked", "progress"),
        ("unconfirmed", "confirmation"),
        ("changed", "changed"),
        ("storage", "deletion"),
        ("dry", None),
        ("apply", None),
    ],
)
def test_reset_fences(conn, case, error, monkeypatch):
    storage = MagicMock()
    storage.discard.return_value = case != "storage"
    conn.execute.return_value.fetchone.return_value = (case != "locked",)
    monkeypatch.setattr(reset, "snapshot", lambda *_: ({"plan_hash": "abc"}, ["report"]))

    def run():
        return reset.transition(
            conn,
            settings(),
            storage,
            apply=case != "dry",
            confirmation=reset.CONFIRMATION,
            plan_hash="different" if case == "changed" else "abc",
            quiesced=case != "unconfirmed",
        )

    if error:
        with pytest.raises(ValueError, match=error):
            run()
    else:
        assert run()["status"] == ("planned" if case == "dry" else "transitioned")
    assert storage.discard.called == (case in {"storage", "apply"})
    assert any(
        "INSERT INTO supabase_migrations" in c.args[0] for c in conn.execute.call_args_list
    ) == (case == "apply")
