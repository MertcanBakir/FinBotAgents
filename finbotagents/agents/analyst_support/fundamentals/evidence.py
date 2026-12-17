"""Prepare period-limited financial statement evidence."""
import logging
import re
from calendar import monthrange
from concurrent.futures import ThreadPoolExecutor, wait
from contextvars import copy_context
from datetime import date
from time import monotonic

from finbotagents.agents import tools
from finbotagents.dataflows.date_window import get_current_date
from finbotagents.dataflows.fundamentals_runtime import runtime
from finbotagents.dataflows.vendors.sec_edgar import company_facts_cache, statement_capture
from finbotagents.dataflows.vendors.yahoo.fundamentals import (
    cached_profile_on_timeout,
    profile_capture,
)
from finbotagents.dataflows.vendors.yahoo.valuation import compare_pe_benchmarks

logger = logging.getLogger(__name__)

TASK_DEADLINE_SECONDS = 30

_SEC_PERIOD_ROW = re.compile(r"^(\d{4}-\d{2}-\d{2})(?: \(\d+ months\))?,")


def _months_before(day, months):
    year, month_index = divmod(day.year * 12 + day.month - 1 - months, 12)
    month = month_index + 1
    return date(year, month, min(day.day, monthrange(year, month)[1]))


def limit_statement_history(data, months):
    """Keep recent SEC period rows and their original headers and units."""
    if not isinstance(data, str) or "\n# SEC EDGAR facts filed on or before " not in data:
        return data
    lines = data.splitlines(keepends=True)
    periods = {
        index: date.fromisoformat(match[1])
        for index, line in enumerate(lines)
        if (match := _SEC_PERIOD_ROW.match(line))
    }
    if not periods:
        return data
    latest = max(periods.values())
    cutoff = _months_before(latest, months)
    return "".join(
        line for index, line in enumerate(lines)
        if index not in periods or periods[index] >= cutoff
    )


def _result_status(value):
    if value is None or value == "" or value == {} or value == []:
        return "unavailable"
    if isinstance(value, str):
        upper = value.strip().upper()
        if "WITHHELD" in upper or upper.startswith(("DATA_UNAVAILABLE", "NO_DATA_AVAILABLE", "NO_DATA", "ERROR", "DATA COULD NOT BE RETRIEVED", "NO DATA RETURNED")):
            return "unavailable"
    if isinstance(value, dict):
        if value.get("unavailable") or value.get("error"):
            return "unavailable"
        if value.get("guidance_unavailable"):
            return "partial" if value.get("guidance_status") == "withdrawn" else "unavailable"
    return "success"


def _report_metrics(measurement):
    """Keep worker state and retry budgets out of completed and timed-out reports."""
    fields = ("duration_seconds", "status", "retries", "timeouts", "cache_hit", "cache_miss",
              "http_requests", "queries", "providers", "provider_failures", "profile_cache",
              "yahoo_calls", "yahoo_seconds", "http_durations", "http_details", "provider_attempts")
    snapshot = measurement.copy()
    if snapshot.get("unmeasured_http"):
        snapshot.pop("http_requests", None)
    return {key: value.copy() if isinstance(value, (dict, list)) else value
            for key, value in snapshot.items() if key in fields}


def collect_fundamentals_evidence(state):
    """Collect report inputs and original SEC facts in one provider pass."""
    args = {"ticker": state["company_of_interest"], "curr_date": state["trade_date"],
            "trade_date": state["trade_date"]}
    sources = (tools.get_fundamentals, tools.get_income_statement, tools.get_balance_sheet,
               tools.get_cashflow, tools.get_company_guidance, tools.get_analyst_price_targets,
               tools.get_valuation_benchmarks)
    data, facts, errors, profile, metrics = {}, {}, {}, {}, {}

    def collect_group(group, benchmark=None, measurement=None):
        data, facts, errors, profile = {}, {}, {}, {}
        runtime_token = runtime.set(measurement)
        start = monotonic()
        token = statement_capture.set(facts)
        profile_token = profile_capture.set(profile)
        cache_token = company_facts_cache.set({})
        try:
            if benchmark:
                method = {"industry": "get_industry_pe", "company_history": "get_company_pe_history"}[benchmark]
                try:
                    data[benchmark] = tools.route_to_vendor(method, args["ticker"], args["trade_date"])
                    measurement["status"] = _result_status(data[benchmark])
                    if measurement["status"] != "success":
                        errors[method] = "provider_error"
                except Exception as exc:
                    data[benchmark] = {"unavailable": f"Data could not be retrieved ({type(exc).__name__})."}
                    measurement["status"] = "error"
                    errors[method] = "provider_error"
                return data, facts, errors, profile, measurement
            statuses = []
            for tool in group:
                query_started = monotonic()
                try:
                    result = tool.func(**args)
                except Exception as exc:
                    logger.warning("Fundamentals source %s failed (%s)", tool.name, type(exc).__name__)
                    errors[tool.name] = "provider_error"
                    result = "Data could not be retrieved."
                    statuses.append("error")
                measurement["queries"][tool.name] = monotonic() - query_started
                data[tool.name] = result or "No data returned."
                status = _result_status(result)
                if status == "success" and tool.name == "get_fundamentals" and profile.get("partial"):
                    status = "partial"
                if status != "success":
                    errors.setdefault(tool.name, "provider_error")
                statuses.append(status)
            measurement["status"] = ("partial" if "partial" in statuses or ("success" in statuses and any(x != "success" for x in statuses))
                                     else "error" if "error" in statuses else "unavailable" if "unavailable" in statuses else "success")
        finally:
            measurement["duration_seconds"] = monotonic() - start
            if measurement["timeouts"] and measurement.get("status") in ("error", "unavailable"):
                measurement["status"] = "timeout"
            measurement.setdefault("status", "success")
            runtime.reset(runtime_token)
            company_facts_cache.reset(cache_token)
            statement_capture.reset(token)
            profile_capture.reset(profile_token)
        return data, facts, errors, profile, measurement

    groups = ((sources[0],), sources[1:4], (sources[4],), (sources[5],))
    started = monotonic()
    executor = ThreadPoolExecutor(max_workers=6)
    def submit(group, name, benchmark=None):
        measurement = {"retries": 0, "timeouts": 0, "cache_hit": 0, "cache_miss": 0,
                       "http_requests": 0, "queries": {}, "deadline": started + TASK_DEADLINE_SECONDS - (min(2, TASK_DEADLINE_SECONDS / 10) if name == "get_fundamentals" else 0)}
        future = executor.submit(copy_context().run, collect_group, group, benchmark, measurement)
        return future, name, group, measurement
    jobs = [submit(group, "financial_statements" if len(group) > 1 else group[0].name) for group in groups]
    jobs.extend(submit((), name, name) for name in ("industry", "company_history"))
    done, _ = wait([job[0] for job in jobs], timeout=max(0, started + TASK_DEADLINE_SECONDS - monotonic()))
    for future, name, group, measurement in jobs:
        if future in done:
            group_data, group_facts, group_errors, group_profile, measurement = future.result()
            data.update(group_data)
            facts.update(group_facts)
            errors.update(group_errors)
            profile.update(group_profile)
            metrics[name] = _report_metrics(measurement)
        else:
            future.cancel()
            snapshot = _report_metrics(measurement)
            snapshot.update(duration_seconds=TASK_DEADLINE_SECONDS, status="timeout",
                            timeouts=max(1, snapshot["timeouts"]))
            metrics[name] = snapshot
            if name == "get_fundamentals" and measurement.get("yahoo_profile_requested"):
                saved = cached_profile_on_timeout(args["ticker"], args["trade_date"], profile)
                if saved:
                    data[name] = saved
                    snapshot.update(status="success", cache_hit=1,
                                    profile_cache={"source": "Yahoo Finance", "observed_on": profile["observed_on"]})
                    snapshot.setdefault("provider_failures", []).append({
                        "method": name, "provider": "yfinance", "reason": "Task timeout",
                    })
                    continue
                snapshot["cache_miss"] = 1
            for tool in group:
                data[tool.name] = "Data could not be retrieved (task timeout)."
                errors[tool.name] = "timeout"
            if not group:
                data[name] = {"unavailable": "Task timeout."}
                errors[name] = "timeout"
    executor.shutdown(wait=False, cancel_futures=True)
    targets = data.get("get_analyst_price_targets")
    if isinstance(targets, dict) and "unavailable" not in targets:
        from finbotagents.dataflows.vendors.yahoo.fundamentals import _MAIN_UNIT
        currency = profile.get("fields", {}).get("currency") or targets.get("quote_currency")
        identity = state.get("instrument_identity") or {}
        if not currency and identity.get("currency_observed_on") == state["trade_date"] == get_current_date():
            currency = identity.get("quote_currency")
        targets.pop("median_vs_reference_pct", None)
        targets["quote_currency"] = currency
        targets["target_currency"] = currency if currency not in _MAIN_UNIT else None
        current, median = targets.get("current"), targets.get("median")
        if targets["target_currency"] and current and current > 0 and median is not None:
            targets["median_vs_reference_pct"] = round((median / current - 1) * 100, 2)
    elapsed = monotonic() - started
    data[sources[6].name] = {key: data[key] for key in ("industry", "company_history")}
    data = {tool.name: data[tool.name] for tool in sources}
    benchmarks = data[tools.get_valuation_benchmarks.name]
    if isinstance(benchmarks, dict):
        data[tools.get_valuation_benchmarks.name] = compare_pe_benchmarks(
            data[tools.get_fundamentals.name], benchmarks)
    return {"sources": data, "facts": facts, "errors": errors, "profile": profile,
            "performance": {"sources": metrics, "collection_seconds": elapsed, "source_errors": len(errors)}}


def run_fundamentals_findings(state):
    from finbotagents.agents.analyst_support.fundamentals.findings import (
        build_fundamentals_findings,
    )
    return build_fundamentals_findings(state, collect_fundamentals_evidence(state))
