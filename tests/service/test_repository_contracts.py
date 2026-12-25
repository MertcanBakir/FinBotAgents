"""Exercise application decisions at the cursor boundary, without simulating SQL semantics."""

from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from finbotagents.service.backend import repository
from finbotagents.service.backend.contracts import StartAnalysis
from finbotagents.service.errors import AnalysisServiceError
from finbotagents.service.memory import MemoryDecision, MemoryOutcome
from tests.support.backend_settings import OWNER, personal_settings, settings

JOB = uuid4()
MODEL = "gpt-5.6-sol"
ROW = {"id": JOB}
ZERO = {"n": 0}
PROVIDER = {"provider": "openai"}
REQUEST = {"ticker": "NVDA", "analysis_date": "2026-01-01", "analysis_horizon": "medium_3m"}
SELECTION = {"connection_id": JOB, "model": MODEL}
PAYLOAD = StartAnalysis(request=REQUEST, models={"quick": SELECTION, "deep": SELECTION})
DECISION = MemoryDecision(
    analysis_id=JOB,
    user_id=OWNER,
    ticker="NVDA",
    analysis_date=date(2026, 1, 1),
    rating="Buy",
    decision="Previous thesis",
    created_at=datetime(2026, 1, 1, tzinfo=UTC),
    evaluation_trading_days=5,
    benchmark="SPY",
)
OUTCOME = MemoryOutcome(
    raw_return=0.1,
    benchmark_return=0.02,
    entry_date=date(2026, 1, 2),
    exit_date=date(2026, 1, 9),
    observed_trading_days=5,
    reflection="Check liquidity",
    resolved_at=datetime(2026, 1, 12, tzinfo=UTC),
)
LESSON = {"decision": DECISION.model_dump(mode="json"), "outcome": OUTCOME.model_dump(mode="json")}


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
        repo=repo, conn=conn, queue=queue, memory=repository.SupabaseMemoryRepository(repo)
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
    assert [args[2] for args in writes[1:]] == ([] if personal else ["quick", "deep"])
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
    for method in (db.repo.mark_verified, db.repo.revoke_connection, db.repo.dispatch_failed):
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
        == repo.orphan_reports(OUTCOME.resolved_at)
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
    for kwargs in [
        {"report": DECISION},
        {"report": DECISION, "decision": DECISION, "status": "success"},
        {"decision": DECISION},
        {"decision": DECISION.model_copy(update={"user_id": uuid4()}), "status": "success"},
    ]:
        with pytest.raises(AnalysisServiceError, match="MEMORY_SCOPE_MISMATCH"):
            finish(**kwargs)
    save.assert_not_called()
    finish(status="partial", report=DECISION)
    save.assert_called_once_with(db.conn, OWNER, DECISION, mobile=True)
    finish(status="success", decision=DECISION)
    assert "INSERT INTO analysis_backend.memory" in db.conn.execute.call_args.args[0]


def test_decision_replay(db):
    db.queue(None, ROW, ROW, ROW, None, LESSON, ROW, None, None)
    with pytest.raises(AnalysisServiceError, match="MEMORY_JOB_NOT_COMPLETED"):
        db.memory.save_decision(DECISION)
    assert db.memory.save_decision(DECISION)
    assert not db.memory.save_decision(DECISION)
    with pytest.raises(AnalysisServiceError, match="MEMORY_IDEMPOTENCY_CONFLICT"):
        db.memory.save_decision(DECISION)


def test_context_budget_and_other_symbols(db):
    def context(**kwargs):
        return db.memory.get_context(
            user_id=OWNER, ticker="NVDA", as_of=OUTCOME.resolved_at, **kwargs
        )

    with pytest.raises(ValueError, match="BUDGET"):
        context(max_chars=499)
    db.conn.execute.return_value.fetchall.side_effect = [
        [],
        [],
        [LESSON],
        [LESSON | {"decision": LESSON["decision"] | {"ticker": "AMD"}}],
    ]
    assert context() == ""
    result = context()
    assert result.count("Previous thesis") == 1 and result.count("Check liquidity") == 2
    assert "AMD" in result and "+8.00%" in result


def test_resolution_fences(db):
    pending = LESSON | {
        "outcome": None,
        "evaluation_token": JOB,
        "evaluation_until": OUTCOME.resolved_at,
    }
    db.queue(None, {"status": "live"}, LESSON, LESSON, LESSON, LESSON, pending, pending, pending)

    def resolve(outcome=OUTCOME, token=None):
        return db.memory.resolve(
            user_id=OWNER, analysis_id=JOB, outcome=outcome, evaluation_token=token
        )

    for _ in range(3):
        assert resolve() is False
    for change in [{"entry_date": DECISION.analysis_date}, {"observed_trading_days": 4}]:
        with pytest.raises(AnalysisServiceError, match="INVALID_MEMORY_EVALUATION_WINDOW"):
            resolve(OUTCOME.model_copy(update=change))
    with pytest.raises(AnalysisServiceError, match="MEMORY_OUTCOME_CONFLICT"):
        resolve(OUTCOME.model_copy(update={"reflection": "changed"}))
    for token in (uuid4(), JOB):
        with pytest.raises(AnalysisServiceError, match="EVALUATION_LEASE_LOST"):
            resolve(token=token)
    assert resolve()


@pytest.mark.parametrize("mode", ["invalid", "empty", "not_due", "missing", "exception", "success"])
def test_evaluation_claim_and_deferral(db, mode, monkeypatch):
    from finbotagents.service.backend import evaluation

    now = OUTCOME.resolved_at
    sessions = evaluation.evaluation_sessions(DECISION, now)
    assert len(sessions) == 6 and not evaluation.evaluation_sessions(DECISION, DECISION.created_at)
    with pytest.raises(AnalysisServiceError, match="NOT_DUE"):
        evaluation.make_outcome(DECISION, [], {}, {}, now)
    prices = MagicMock()
    prices.closes.return_value = {} if mode == "missing" else dict.fromkeys(sessions, 100)
    if mode == "exception":
        prices.closes.side_effect = OSError()
    resolve = MagicMock()
    monkeypatch.setattr(evaluation.SupabaseMemoryRepository, "resolve", resolve)
    job = evaluation.EvaluationJob(
        db.repo,
        prices=prices,
        now=lambda: now,
        calendar=lambda *_: [] if mode == "not_due" else sessions,
    )
    if mode == "invalid":
        with pytest.raises(ValueError, match="LIMIT"):
            job.run(0)
        return
    db.queue(None if mode == "empty" else LESSON | {"user_id": OWNER, "analysis_id": JOB})
    counts = job.run(1)
    assert counts == {
        "evaluated": int(mode == "success"),
        "deferred": int(mode in ("not_due", "missing")),
        "failed": int(mode == "exception"),
    }
    assert resolve.called == (mode == "success")
    if resolve.called:
        assert resolve.call_args.kwargs["user_id"] == OWNER
        assert resolve.call_args.kwargs["outcome"].raw_return == 0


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
            as_of=OUTCOME.resolved_at,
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
