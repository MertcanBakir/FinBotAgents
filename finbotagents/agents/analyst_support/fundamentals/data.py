"""Point-in-time financial fact selection and numeric normalization."""

import math
from datetime import date

from finbotagents.dataflows.vendors.sec_edgar import _STATEMENTS


def _number(value):
    return (
        value
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        else None
    )


def _days(start, end):
    try:
        return (date.fromisoformat(end) - date.fromisoformat(start)).days
    except (TypeError, ValueError):
        return None


def _facts(evidence, kind, period_type, day):
    """Select latest filed facts per metric, period and unit; never mix units."""
    selected = {}
    tags = dict(_STATEMENTS[kind])
    for row in evidence.get("facts", {}).get(kind, []):
        observation = row.get("filed_on") or row.get("observed_on") or "9999"
        if observation > day or row.get("end", "9999") > day:
            continue
        duration = _days(row.get("start"), row.get("end"))
        if kind != "balance_sheet":
            if duration is None or not (
                60 <= duration <= 115 if period_type == "quarter" else 300 <= duration <= 400
            ):
                continue
            if period_type == "annual" and not str(row.get("form") or "").startswith(
                ("10-K", "20-F", "40-F")
            ):
                continue
        if _number(row.get("value")) is None:
            continue
        key = (row["metric"], row["end"], row["unit"])
        old = selected.get(key)
        if row.get("source") != "SEC EDGAR":
            if kind != "balance_sheet":
                continue
            if old is None or observation > (old.get("filed_on") or old.get("observed_on") or ""):
                selected[key] = row
            continue
        rank = tags[row["metric"]].index(row["tag"])
        if (
            old is None
            or rank < tags[old["metric"]].index(old["tag"])
            or (row["tag"] == old["tag"] and row["filed_on"] > old["filed_on"])
        ):
            selected[key] = row
    return selected


def _get(facts, metric, end, unit):
    return facts.get((metric, end, unit))


def _datum(row):
    return {
        k: row[k]
        for k in (
            "value",
            "unit",
            "start",
            "end",
            "filed_on",
            "observed_on",
            "tag",
            "source",
            "source_url",
            "basis",
            "precision",
        )
        if row.get(k) is not None
    }


def _pct(current, previous):
    if previous <= 0:
        return None
    return (current - previous) / previous * 100


def _safe(value):
    if isinstance(value, dict):
        return {str(k): _safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_safe(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def resolve_latest_standalone_quarter(evidence, day, current_end=""):
    """Select a newer, dated and comparable directly reported standalone quarter."""
    row = evidence.get("facts", {}).get("release_quarter")
    if not isinstance(row, dict):
        return None
    published, end = row.get("filed_on"), row.get("period_end")
    revenue = row.get("revenue")
    if (
        not published
        or not end
        or _days(published, day) is None
        or _days(end, day) is None
        or published > day
        or end > day
        or _days(end, published) is None
        or published < end
        or end <= current_end
        or row.get("period_type") != "standalone_quarter"
        or row.get("basis") != "gaap"
        or not row.get("source")
        or not row.get("currency")
        or not isinstance(revenue, dict)
        or _number(revenue.get("value")) is None
        or revenue.get("unit") != row.get("currency")
        or revenue.get("end") != end
        or (revenue.get("filed_on") is not None and revenue.get("filed_on") != published)
        or (revenue.get("source") is not None and revenue.get("source") != row.get("source"))
    ):
        return None
    return row


