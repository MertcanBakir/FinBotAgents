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
        line for index, line in enumerate(lines) if index not in periods or periods[index] >= cutoff
    )


def _result_status(value):
    if value is None or value == "" or value == {} or value == []:
        return "unavailable"
    if isinstance(value, str):
        upper = value.strip().upper()
        if "WITHHELD" in upper or upper.startswith(
            (
                "DATA_UNAVAILABLE",
                "NO_DATA_AVAILABLE",
                "NO_DATA",
                "ERROR",
                "DATA COULD NOT BE RETRIEVED",
                "NO DATA RETURNED",
            )
        ):
            return "unavailable"
    if isinstance(value, dict):
        if value.get("unavailable") or value.get("error"):
            return "unavailable"
        if value.get("guidance_unavailable"):
            return "partial" if value.get("guidance_status") == "withdrawn" else "unavailable"
    return "success"


def _report_metrics(measurement):
    """Keep worker state and retry budgets out of completed and timed-out reports."""
    fields = (
        "duration_seconds",
        "status",
        "retries",
        "timeouts",
        "cache_hit",
        "cache_miss",
        "http_requests",
        "queries",
        "providers",
        "provider_failures",
        "profile_cache",
        "yahoo_calls",
        "yahoo_seconds",
        "http_durations",
        "http_details",
        "provider_attempts",
    )
    snapshot = measurement.copy()
    if snapshot.get("unmeasured_http"):
        snapshot.pop("http_requests", None)
    return {
        key: value.copy() if isinstance(value, (dict, list)) else value
        for key, value in snapshot.items()
        if key in fields
    }


_GROUPS = {
    "get_fundamentals": ("get_fundamentals",),
    "financial_statements": ("get_income_statement", "get_balance_sheet", "get_cashflow"),
    "get_company_guidance": ("get_company_guidance",),
    "get_analyst_price_targets": ("get_analyst_price_targets",),
}
_BENCHMARKS = {"industry": "get_industry_pe", "company_history": "get_company_pe_history"}


def _group_status(statuses):
    if "partial" in statuses or ("success" in statuses and len(set(statuses)) > 1):
        return "partial"
    if "error" in statuses:
        return "error"
    return "unavailable" if "unavailable" in statuses else "success"


def _collect_group(args, group, benchmark, measurement):
    data, facts, errors, profile = {}, {}, {}, {}
    runtime_token = runtime.set(measurement)
    start = monotonic()
    token = statement_capture.set(facts)
    profile_token = profile_capture.set(profile)
    cache_token = company_facts_cache.set({})
    try:
        if benchmark:
            method = _BENCHMARKS[benchmark]
            try:
                data[benchmark] = tools.route_to_vendor(method, args["ticker"], args["trade_date"])
                measurement["status"] = _result_status(data[benchmark])
                if measurement["status"] != "success":
                    errors[method] = "provider_error"
            except Exception as exc:
                data[benchmark] = {
                    "unavailable": f"Data could not be retrieved ({type(exc).__name__})."
                }
                measurement["status"] = "error"
                errors[method] = "provider_error"
            return data, facts, errors, profile, measurement
        statuses = []
        for tool in group:
            query_started = monotonic()
            try:
                result = getattr(tools, tool)(**args)
            except Exception as exc:
                logger.warning("Fundamentals source %s failed (%s)", tool, type(exc).__name__)
                errors[tool] = "provider_error"
                result = "Data could not be retrieved."
                statuses.append("error")
            measurement["queries"][tool] = monotonic() - query_started
            data[tool] = result or "No data returned."
            status = _result_status(result)
            if status == "success" and tool == "get_fundamentals" and profile.get("partial"):
                status = "partial"
            if status != "success":
                errors.setdefault(tool, "provider_error")
            statuses.append(status)
        measurement["status"] = _group_status(statuses)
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


def _submit(executor, args, started, name, group):
    benchmark = name if name in _BENCHMARKS else None
    measurement = {
        "retries": 0,
        "timeouts": 0,
        "cache_hit": 0,
        "cache_miss": 0,
        "http_requests": 0,
        "queries": {},
        "deadline": started
        + TASK_DEADLINE_SECONDS
        - (min(2, TASK_DEADLINE_SECONDS / 10) if name == "get_fundamentals" else 0),
    }
    future = executor.submit(
        copy_context().run, _collect_group, args, group, benchmark, measurement
    )
    return future, name, group, measurement


def _execute_tasks(args, started):
    groups = _GROUPS | dict.fromkeys(_BENCHMARKS, ())
    executor = ThreadPoolExecutor(max_workers=len(groups))
    try:
        jobs = [_submit(executor, args, started, name, group) for name, group in groups.items()]
        done, _ = wait(
            [job[0] for job in jobs], timeout=max(0, started + TASK_DEADLINE_SECONDS - monotonic())
        )
        return jobs, done
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


def _recover_profile(args, profile, snapshot):
    saved = cached_profile_on_timeout(args["ticker"], args["trade_date"], profile)
    if saved:
        snapshot.update(
            status="success",
            cache_hit=1,
            profile_cache={
                "source": "Yahoo Finance",
                "observed_on": profile["observed_on"],
            },
        )
        snapshot.setdefault("provider_failures", []).append(
            {
                "method": "get_fundamentals",
                "provider": "yfinance",
                "reason": "Task timeout",
            }
        )
        return saved
    snapshot["cache_miss"] = 1
    return None


def _merge_results(args, jobs, done):
    data, facts, errors, profile, metrics = {}, {}, {}, {}, {}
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
            snapshot.update(
                duration_seconds=TASK_DEADLINE_SECONDS,
                status="timeout",
                timeouts=max(1, snapshot["timeouts"]),
            )
            metrics[name] = snapshot
            if name == "get_fundamentals" and measurement.get("yahoo_profile_requested"):
                saved = _recover_profile(args, profile, snapshot)
                if saved:
                    data[name] = saved
                    continue
            for tool in group:
                data[tool] = "Data could not be retrieved (task timeout)."
                errors[tool] = "timeout"
            if not group:
                data[name] = {"unavailable": "Task timeout."}
                errors[name] = "timeout"

    return {
        "sources": data,
        "facts": facts,
        "errors": errors,
        "profile": profile,
        "performance": {"sources": metrics, "source_errors": len(errors)},
    }


def _enrich_price_targets(state, data, profile):
    targets = data.get("get_analyst_price_targets")
    if isinstance(targets, dict) and "unavailable" not in targets:
        from finbotagents.dataflows.vendors.yahoo.fundamentals import _MAIN_UNIT

        currency = profile.get("fields", {}).get("currency") or targets.get("quote_currency")
        identity = state.get("instrument_identity") or {}
        if (
            not currency
            and identity.get("currency_observed_on") == state["trade_date"] == get_current_date()
        ):
            currency = identity.get("quote_currency")
        targets.pop("median_vs_reference_pct", None)
        targets["quote_currency"] = currency
        targets["target_currency"] = currency if currency not in _MAIN_UNIT else None
        current, median = targets.get("current"), targets.get("median")
        if targets["target_currency"] and current and current > 0 and median is not None:
            targets["median_vs_reference_pct"] = round((median / current - 1) * 100, 2)


def _enrich_benchmarks(data, profile):
    benchmarks = {key: data.pop(key) for key in _BENCHMARKS}
    data["get_valuation_benchmarks"] = compare_pe_benchmarks(
        profile.get("fields", {}).get("trailingPE"), benchmarks
    )


def collect_fundamentals_evidence(state):
    """Collect each source once and keep timed-out tasks out of the report."""
    args = {
        "ticker": state["company_of_interest"],
        "curr_date": state["trade_date"],
        "trade_date": state["trade_date"],
    }
    started = monotonic()
    evidence = _merge_results(args, *_execute_tasks(args, started))
    data, profile = evidence["sources"], evidence["profile"]
    _enrich_price_targets(state, data, profile)
    evidence["performance"]["collection_seconds"] = monotonic() - started
    _enrich_benchmarks(data, profile)
    return evidence
