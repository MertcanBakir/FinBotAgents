"""Exercise application decisions at the cursor boundary, without simulating SQL semantics."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from finbotagents.service.backend import repository
from finbotagents.service.backend.contracts import StartAnalysis
from finbotagents.service.errors import AnalysisServiceError
from tests.support.backend_settings import OWNER, personal_settings, settings

JOB = uuid4()
MODEL = "gpt-5.6-sol"
ROW = {"id": JOB}
ZERO = {"n": 0}
PROVIDER = {"provider": "openai"}
REQUEST = {"ticker": "NVDA", "analysis_date": "2026-01-01", "analysis_horizon": "medium_3m"}
QUICK_CONNECTION, DEEP_CONNECTION = uuid4(), uuid4()
AS_OF = datetime(2026, 2, 1, tzinfo=UTC)
PAYLOAD = StartAnalysis(
    request=REQUEST,
    models={
        "quick": {"connection_id": QUICK_CONNECTION, "model": MODEL},
        "deep": {"connection_id": DEEP_CONNECTION, "model": MODEL},
    },
)


@pytest.fixture
def db(monkeypatch):
    conn = MagicMock()
    connect = MagicMock()
    connect.return_value.__enter__.return_value = conn
    monkeypatch.setattr(repository.psycopg, "connect", connect)
    repo = repository.Repository(settings())

    def queue(*rows):
        conn.execute.return_value.fetchone.side_effect = rows

    return SimpleNamespace(
        repo=repo, conn=conn, queue=queue
    )


@pytest.mark.parametrize(
    "rows,error",
    [
        ([{"request_hash": "different"}], "IDEMPOTENCY_CONFLICT"),
        ([None, None], "CONNECTION_NOT_FOUND"),
        ([None, PROVIDER, {"provider": "chatgpt"}], "MODEL_NOT_ALLOWED"),
        ([None, {"provider": "unknown"}], "MODEL_NOT_ALLOWED"),
        ([None, PROVIDER, PROVIDER, None], "INSTRUMENT_NOT_SUPPORTED"),
        ([None, PROVIDER, PROVIDER, ROW, {"n": 99999}], "DAILY_ANALYSIS_LIMIT"),
        ([None, PROVIDER, PROVIDER, ROW, ZERO, {"n": 99999}], "CAPACITY_FULL"),
    ],
)
def test_rejected_reservation_has_no_insert(db, rows, error):
    db.queue(*rows)
    with pytest.raises(AnalysisServiceError, match=error):
        db.repo.reserve(OWNER, JOB, PAYLOAD)
    assert not any("INSERT" in call.args[0] for call in db.conn.execute.call_args_list)


@pytest.mark.parametrize("personal", [True, False])
def test_reservation_and_replay(db, personal, tmp_path):
    payload = PAYLOAD
    if personal:
        db.repo.settings = personal_settings(tmp_path)
        payload = StartAnalysis(
            request=REQUEST, auth_type="personal_chatgpt", quick_model=MODEL, deep_model=MODEL
        )
        db.queue(None, None)
        with pytest.raises(AnalysisServiceError, match="MODEL_NOT_ALLOWED"):
            db.repo.reserve(OWNER, JOB, payload)
        responses = [{"models": [{"name": "Sol", "id": MODEL}]}]
    else:
        responses = [PROVIDER, PROVIDER]
    db.queue(None, *responses, ROW, ZERO, ZERO, ROW)
    assert db.repo.reserve(OWNER, JOB, payload) == (ROW, True)
    writes = [
        c.args[1]
        for c in db.conn.execute.call_args_list
        if "INSERT INTO analysis_backend.job" in c.args[0]
    ]
    provider = "chatgpt" if personal else "openai"
    assert writes[0][5].obj == {
        tier: {"provider": provider, "model": MODEL} for tier in ("quick", "deep")
    }
    expected = [] if personal else [("quick", QUICK_CONNECTION), ("deep", DEEP_CONNECTION)]
    assert [args[2:] for args in writes[1:]] == expected
    old = ROW | {"request_hash": writes[0][3]}
    db.queue(old)
    assert db.repo.reserve(OWNER, JOB, payload) == (old, False)


def test_catalog_validation(db):
    model = {"id": MODEL, "name": "Sol"}
    db.queue(
        None, {"models": {}}, {"models": [None, {}, {"id": ""}, {"id": "a", "name": ""}, model]}
    )
    assert db.repo.provider_models("openai") == []
    assert db.repo.provider_models("openai") == []
    assert db.repo.provider_models("openai") == [model]
    with pytest.raises(AnalysisServiceError, match="MODEL_CATALOG_EMPTY"):
        db.repo.replace_provider_models(
            "openai", [(None, MODEL), ("", MODEL), ("a", None), ("a", "")]
        )
    assert db.repo.replace_provider_models("openai", [("Sol", MODEL), ("other", MODEL)]) == [model]


def test_owner_limits_and_connections(db):
    db.queue({"hits": 120}, {"hits": 121}, {"n": 10}, {"n": 9}, None, ROW)
    db.repo.throttle(OWNER)
    with pytest.raises(AnalysisServiceError, match="RATE_LIMITED"):
        db.repo.throttle(OWNER)
    with pytest.raises(AnalysisServiceError, match="CONNECTION_LIMIT"):
        db.repo.add_connection(OWNER, JOB, "openai", "sealed")
    db.repo.add_connection(OWNER, JOB, "openai", "sealed")
    with pytest.raises(AnalysisServiceError, match="CONNECTION_NOT_FOUND"):
        db.repo.connection(OWNER, JOB)
    assert db.repo.connection(OWNER, JOB) == ROW
    db.conn.execute.return_value.fetchall.return_value = [ROW]
    assert db.repo.connections(OWNER) == [ROW]
    for method in (db.repo.mark_verified, db.repo.revoke_connection):
        method(OWNER, JOB)
        assert db.conn.execute.call_args.args[1] == (OWNER, JOB)


def test_job_lifecycle(db):
    repo = db.repo
    db.queue(None, ROW, None, ROW, None, ROW, ROW, None, None, {"report_path": "abc"}, {"n": 1})
    assert repo.next_reserved() is None
    assert repo.next_reserved() == JOB
    for method, args, error in [
        (repo.job, (OWNER, JOB), "ANALYSIS_NOT_FOUND"),
        (repo.claim, (JOB,), "WORKER_CLAIM_REJECTED"),
    ]:
        with pytest.raises(AnalysisServiceError, match=error):
            method(*args)
        assert method(*args) == ROW
    with pytest.raises(ValueError, match="INVALID_STAGE"):
        repo.heartbeat(OWNER, JOB, JOB, "bad")
    assert repo.heartbeat(OWNER, JOB, JOB)
    assert not repo.lease_alive(OWNER, JOB, JOB)
    assert not repo.report_is_referenced(OWNER, JOB, "abc")
    assert repo.report_is_referenced(OWNER, JOB, "abc")
    db.conn.execute.return_value.fetchall.return_value = [ROW]
    assert repo.history(OWNER, 1, 0) == ([ROW], 1)
    assert (
        repo.execution_bindings(OWNER, JOB)
        == repo.reap()
        == repo.orphan_reports(AS_OF)
        == [ROW]
    )


def test_finish_checks_scope_and_lease(db, monkeypatch):
    from finbotagents.service.backend.repositories import live

    save = MagicMock()
    monkeypatch.setattr(live, "save_report", save)

    def finish(**kwargs):
        db.repo.finish(OWNER, JOB, JOB, **kwargs)

    with pytest.raises(ValueError, match="INVALID_STATUS"):
        finish(status="reserved")
    db.queue(None)
    with pytest.raises(AnalysisServiceError, match="WORKER_LEASE_LOST"):
        finish()
    db.conn.execute.return_value.fetchone.side_effect = None
    db.conn.execute.return_value.fetchone.return_value = ROW
    finish()
    from tests.support.live_report import example

    report = example().model_copy(update={"analysis_id": JOB})
    with pytest.raises(AnalysisServiceError, match="MEMORY_SCOPE_MISMATCH"):
        finish(report=report)
    with pytest.raises(AnalysisServiceError, match="MEMORY_SCOPE_MISMATCH"):
        finish(status="success", report=example())
    save.assert_not_called()
    finish(status="partial", report=report)
    save.assert_called_once_with(db.conn, OWNER, report, mobile=True)


@pytest.mark.parametrize("has_plan", [True, False])
def test_live_report_insert_and_replay(db, has_plan):
    from psycopg.types.json import Jsonb

    from finbotagents.service.backend.repositories import live
    from tests.support.live_report import example

    report = example()
    if not has_plan:
        report = report.model_copy(update={"trader_proposal": None})
    db.queue(ROW, ROW, ROW)
    assert live.save_report(db.conn, OWNER, report, mobile=has_plan)
    writes = db.conn.execute.call_args_list
    assert len(writes) == 2 + int(has_plan)
    decision = next(
        x.obj for x in writes[0].args[1] if isinstance(x, Jsonb) and "submission_hash" in x.obj
    )
    db.queue(None, {"decision": decision}, None, {"decision": {}})
    assert not live.save_report(db.conn, OWNER, report, mobile=has_plan)
    with pytest.raises(AnalysisServiceError, match="IDEMPOTENCY"):
        live.save_report(db.conn, OWNER, report, mobile=has_plan)


def test_context_row_limit_and_nulls(db):
    from finbotagents.service.backend.repositories import live

    row = dict.fromkeys(
        [
            "stock_return_pct",
            "alpha_pct",
            "directional_result",
            "relative_result",
            "action",
            "evaluation_result",
            "evidence",
            "evaluation_summary",
        ]
    )
    row.update(
        ticker="NVDA",
        analysis_date="2026-01-01",
        analysis_horizon="short_1m",
        research_rating="Buy",
        evidence="a" * 1000,
    )
    db.conn.execute.return_value.fetchall.side_effect = [[], [row, row]]

    def context():
        return live.read_context(
            db.repo,
            user_id=OWNER,
            ticker="NVDA",
            horizon="short_1m",
            asset_type="stock",
            sector=None,
            as_of=AS_OF,
            max_chars=200,
        )

    assert context().count == 0
    block = context()
    assert len(block.text) == 200 and block.count == 1 and "n/a" in block.text


@pytest.mark.parametrize(
    "action", ["login", "logout", "status", "models", "invalid", "expired", "unsafe"]
)
def test_session_admin_commands(action, monkeypatch):
    from finbotagents.service.backend import personal

    auth = MagicMock()
    auth.list_models.return_value = ["demo"]
    configure = MagicMock(return_value=auth)
    with pytest.raises(AnalysisServiceError, match="PROVIDER_NOT_AVAILABLE"):
        personal.configure_auth(settings())
    monkeypatch.setattr(personal, "configure_auth", configure)
    if action in ("expired", "unsafe"):
        configure.side_effect = [
            auth,
            AnalysisServiceError(
                "CHATGPT_LOGIN_REQUIRED" if action == "expired" else "CHATGPT_STORAGE_UNSAFE"
            ),
        ]
    if action in ("unsafe", "invalid"):
        with pytest.raises(
            AnalysisServiceError, match="UNSAFE" if action == "unsafe" else "INVALID_SESSION_ACTION"
        ):
            personal.manage_session(settings(), "status" if action == "unsafe" else action)
        return
    result = personal.manage_session(settings(), "status" if action == "expired" else action)
    if action == "models":
        assert result == {"models": ["demo"]}
    else:
        assert result["signed_in"] == (action in ("login", "status"))
        assert auth.sign_in.called == (action == "login")
        assert auth.sign_out.called == (action == "logout")
