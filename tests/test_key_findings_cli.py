import json
import re
from unittest.mock import Mock

import pandas as pd
from langchain_core.messages import AIMessage
from typer.testing import CliRunner

from cli.main import app
from finbotagents.agents.analyst_support import market as support
from finbotagents.agents.analysts import market_analyst
from finbotagents.dataflows.errors import NoMarketDataError


def test_local_findings_match_analyst_without_llm(monkeypatch):
    close = pd.Series(range(100, 450), dtype=float)
    rows = pd.DataFrame({"Date": pd.bdate_range(end="2026-11-03", periods=350), "Open": close,
                         "High": close + 1, "Low": close - 1, "Close": close, "Volume": 1000})
    rows.attrs["yahoo_daily_provenance"] = {"observed_at": "2026-11-04T13:00:00+00:00",
                                             "exchange_timezone": "America/New_York"}
    monkeypatch.setattr(support, "load_prices", lambda *args, **kwargs: rows)
    llm = Mock()
    llm.invoke.return_value = AIMessage(content="Report")
    state = {"company_of_interest": "NVDA", "trade_date": "2026-11-03", "analysis_horizon": "medium_3m"}
    expected = market_analyst.create_market_analyst(llm)(state)["market_key_findings"]
    result = CliRunner().invoke(app, ["key-findings", "--ticker", "NVDA", "--date", "2026-11-03", "--horizon", "medium_3m"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["market"]["medium_3m"] == expected
    assert llm.invoke.call_count == 1


def test_all_horizons_and_invalid_analyst(monkeypatch):
    monkeypatch.setattr(support, "run_market_findings", lambda state: {"status": "available", "horizon": state["analysis_horizon"]})
    runner = CliRunner()
    args = ["key-findings", "--ticker", "NVDA", "--date", "2026-11-03", "--horizon", "all"]
    result = runner.invoke(app, args)
    assert result.exit_code == 0
    assert list(json.loads(result.stdout)["market"]) == ["short_1m", "medium_3m", "long_12m"]
    assert runner.invoke(app, args + ["--analysts", "unknown"]).exit_code == 2
    assert runner.invoke(app, ["key-findings", "--ticker", "NVDA", "--date", "bad", "--horizon", "all"]).exit_code == 2


def test_unavailable_data_produces_json_and_failure_exit(monkeypatch):
    monkeypatch.setattr(support, "load_prices", Mock(side_effect=NoMarketDataError("NVDA", detail="none")))
    result = CliRunner().invoke(app, ["key-findings", "--ticker", "NVDA", "--date", "2026-11-03", "--horizon", "short_1m"])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["market"]["short_1m"]["status"] == "unavailable"


def test_no_completed_candle_has_same_unavailable_result_in_both_paths(monkeypatch):
    rows = pd.DataFrame({"Date": [pd.Timestamp("2026-11-03")], "Close": [100.0]})
    monkeypatch.setattr(support, "load_prices", Mock(return_value=rows))
    state = {"company_of_interest": "NVDA", "trade_date": "2026-11-03", "analysis_horizon": "short_1m"}
    llm = Mock()
    report = market_analyst.create_market_analyst(llm)(state)
    local = support.run_market_findings(state)
    assert report["market_key_findings"] == local
    assert local["status"] == "unavailable"
    assert local["unavailable"]["market_data"] == "no_completed_candle"
    llm.invoke.assert_not_called()


def _rows_for_findings(count=350):
    close = pd.Series(range(100, 100 + count), dtype=float)
    rows = pd.DataFrame({"Date": pd.bdate_range(end="2026-11-03", periods=count),
                         "Open": close, "High": close + 1, "Low": close - 1,
                         "Close": close, "Volume": 1000.0})
    rows.attrs["yahoo_daily_provenance"] = {"observed_at": "2026-11-04T13:00:00+00:00",
                                             "exchange_timezone": "America/New_York"}
    return rows


def test_partial_history_and_missing_volume_have_reasons(monkeypatch):
    rows = _rows_for_findings(30).drop(columns="Volume")
    monkeypatch.setattr(support, "load_prices", lambda *args, **kwargs: rows)
    result = support.run_market_findings({"company_of_interest": "NVDA", "trade_date": "2026-11-03",
                                          "analysis_horizon": "medium_3m"})
    assert result["status"] == "partial"
    assert result["findings"]["rvol_20"] is None
    assert result["unavailable"]["rvol_20"]
    assert result["findings"]["sma"]["200"]["value"] is None
    assert result["unavailable"]["sma.200.value"]
    json.dumps(result, allow_nan=False)


def test_last_unconfirmed_candle_excluded_from_both_paths(monkeypatch):
    rows = _rows_for_findings(100)
    rows.loc[99, ["Close", "High"]] = 99999
    rows.attrs["yahoo_daily_provenance"] = {"observed_at": "2026-11-03T16:30:00Z",
        "market_time": "2026-11-03T16:28:00Z", "session_start": "2026-11-03T14:30:00Z",
        "session_end": "2026-11-03T21:00:00Z", "exchange_timezone": "America/New_York"}
    monkeypatch.setattr(support, "load_prices", lambda *args, **kwargs: rows)
    state = {"company_of_interest": "NVDA", "trade_date": "2026-11-03", "analysis_horizon": "short_1m"}
    local = support.run_market_findings(state)
    llm = Mock()
    llm.invoke.return_value = AIMessage(content="Report")
    analyst = market_analyst.create_market_analyst(llm)(state)
    assert local == analyst["market_key_findings"]
    assert local["completed_bars"] == 99
    assert local["findings"]["close"] == 198.0
    assert "99999" not in llm.invoke.call_args.args[0][-1].content


def test_zones_with_invalid_recent_ranges_are_partial(monkeypatch):
    rows = _rows_for_findings(180)
    rows.loc[150:, ["High", "Low"]] = float("nan")
    monkeypatch.setattr(support, "load_prices", lambda *args, **kwargs: rows)
    result = support.run_market_findings({"company_of_interest": "NVDA", "trade_date": "2026-11-03",
                                          "analysis_horizon": "short_1m"})
    assert result["status"] == "partial"
    assert result["findings"]["zones"]["status"] == "partial"
    assert "zones" in result["unavailable"]


def test_zero_close_marks_derived_nulls_and_zones_unavailable(monkeypatch):
    rows = _rows_for_findings(350)
    rows.loc[349, "Close"] = 0.0
    monkeypatch.setattr(support, "load_prices", lambda *args, **kwargs: rows)
    result = support.run_market_findings({"company_of_interest": "NVDA", "trade_date": "2026-11-03",
                                          "analysis_horizon": "medium_3m"})
    assert result["findings"]["atr_14"]["atr_pct"] is None
    assert "atr_14.atr_pct" in result["unavailable"]
    assert result["findings"]["zones"]["status"] == "unavailable"
    assert result["findings"]["zones"]["items"] == []
    assert result["status"] == "partial"


def test_long_horizon_has_histogram_trend_seen_by_report(monkeypatch):
    rows = _rows_for_findings(1000)
    monkeypatch.setattr(support, "load_prices", lambda *args, **kwargs: rows)
    llm = Mock()
    llm.invoke.return_value = AIMessage(content="Report")
    state = {"company_of_interest": "NVDA", "trade_date": "2026-11-03", "analysis_horizon": "long_12m"}
    result = market_analyst.create_market_analyst(llm)(state)
    trend = result["market_key_findings"]["findings"]["macd_24_52_18"]["histogram_abs_change_3_bars"]
    assert trend in llm.invoke.call_args.args[0][-1].content


def test_valid_flat_window_has_no_zones_but_is_available(monkeypatch):
    rows = _rows_for_findings(180)
    rows["Close"] = 100.0
    rows["High"] = 101.0
    rows["Low"] = 99.0
    monkeypatch.setattr(support, "load_prices", lambda *args, **kwargs: rows)
    result = support.run_market_findings({"company_of_interest": "NVDA", "trade_date": "2026-11-03",
                                          "analysis_horizon": "short_1m"})
    assert result["findings"]["zones"] == {"status": "available", "items": []}
    assert "zones" not in result["unavailable"]


def test_report_and_findings_share_derived_values(monkeypatch):
    rows = _rows_for_findings(350)
    monkeypatch.setattr(support, "load_prices", lambda *args, **kwargs: rows)
    llm = Mock()
    llm.invoke.return_value = AIMessage(content="Report")
    state = {"company_of_interest": "NVDA", "trade_date": "2026-11-03", "analysis_horizon": "medium_3m"}
    result = market_analyst.create_market_analyst(llm)(state)
    findings = result["market_key_findings"]["findings"]
    prompt = llm.invoke.call_args.args[0][-1].content
    assert f"close_50_sma Price-to-MA %={findings['sma']['50']['price_to_ma_pct']:.2f}" in prompt
    atr_pct = float(re.search(r"atr_14 ATR %=([^\n]+)", prompt).group(1))
    assert abs(atr_pct - findings["atr_14"]["atr_pct"]) < 0.005


def test_low_price_findings_preserve_precision_in_json(monkeypatch):
    import math

    rows = _rows_for_findings(180)
    prices = [0.0009344689 + 0.00004 * math.sin(i / 4) for i in range(len(rows))]
    rows["Close"] = prices
    rows["Open"] = prices
    rows["High"] = [p + 0.00001 for p in prices]
    rows["Low"] = [p - 0.00001 for p in prices]
    monkeypatch.setattr(support, "load_prices", lambda *args, **kwargs: rows)
    result = CliRunner().invoke(app, ["key-findings", "--ticker", "TEST-USD", "--date", "2026-11-03",
                                     "--horizon", "short_1m"])
    assert result.exit_code == 0, result.output
    findings = json.loads(result.stdout)["market"]["short_1m"]["findings"]
    assert findings["close"] == prices[-1]
    assert 0 < findings["atr_14"]["value"] < 0.01
    assert 0 < abs(findings["macd_8_21_5"]["macd"]) < 0.01
    assert findings["zones"]["status"] == "available"
    assert findings["zones"]["items"]
    assert all(0 < zone["lower"] < zone["upper"] < 0.01 for zone in findings["zones"]["items"])


def test_partial_zones_keep_candidates_with_incomplete_data(monkeypatch):
    import math

    rows = _rows_for_findings(180)
    close = [100 + 5 * math.sin(i / 4) for i in range(len(rows))]
    rows["Close"] = close
    rows["High"] = [price + 1 for price in close]
    rows["Low"] = [price - 1 for price in close]
    rows.loc[140, "High"] = float("nan")
    monkeypatch.setattr(support, "load_prices", lambda *args, **kwargs: rows)
    state = {"company_of_interest": "NVDA", "trade_date": "2026-11-03", "analysis_horizon": "short_1m"}
    result = support.run_market_findings(state)
    zones = result["findings"]["zones"]
    assert result["status"] == "partial"
    assert zones["status"] == "partial"
    assert zones["items"]
    assert result["unavailable"]["zones"] == "incomplete_price_or_atr_data"


def test_unavailable_zones_exclude_previously_calculated_candidates(monkeypatch):
    import math

    rows = _rows_for_findings(180)
    close = [100 + 5 * math.sin(i / 4) for i in range(len(rows))]
    rows["Close"] = close
    rows["High"] = [price + 1 for price in close]
    rows["Low"] = [price - 1 for price in close]
    rows.loc[179, "Close"] = 0.0
    monkeypatch.setattr(support, "load_prices", lambda *args, **kwargs: rows)
    state = {"company_of_interest": "NVDA", "trade_date": "2026-11-03", "analysis_horizon": "short_1m"}
    evidence = support.collect_market_evidence(state)
    assert evidence.zones  # The zone calculator can produce candidates even when the close is invalid.
    result = support.market_findings_from_evidence(state, evidence)
    assert result["findings"]["zones"] == {"status": "unavailable", "items": []}
