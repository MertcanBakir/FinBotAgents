"""Fundamentals presentation contract for Research Manager context."""

import re
from collections.abc import Mapping

from finbotagents.agents.analyst_support.research_formatting import (
    _COMMON,
    _OMIT,
    _label,
    _render_mapping,
)

INCLUDED_FIELDS = _COMMON | frozenset({"guidance", "growth", "profitability", "liquidity", "cash_flow", "valuation", "price_targets", "latest_quarter", "latest_available_standalone_quarter", "revenue", "prior_revenue", "eps", "prior_eps", "eps_change_absolute", "eps_transition", "revenue_growth_yoy_pct", "eps_growth_yoy_pct", "fiscal_year_weeks", "period_status", "fiscal_period", "period_end_candidates", "metric", "low", "high", "mean", "median", "current", "target_currency", "reference_price_date", "reference_price_date_status", "median_vs_reference_pct", "current_ratio", "Cash and Equivalents", "Current Assets", "Current Liabilities", "Operating Cash Flow", "Capital Expenditure", "reported_free_cash_flow", "prior_reported_free_cash_flow", "reported_free_cash_flow_change", "reported_free_cash_flow_growth_yoy_pct", "derived_free_cash_flow", "prior_derived_free_cash_flow", "derived_free_cash_flow_change", "derived_free_cash_flow_growth_yoy_pct", "free_cash_flow_growth_yoy_pct", "free_cash_flow_transition", "derived_free_cash_flow_transition", "free_cash_flow_growth_method", "derived_free_cash_flow_growth_method", "statement_period_end", "reported_fcf_period_end", "comparison_period_end", "forward_pe", "trailing_pe", "roe_pct", "debt_to_equity_pct", "gross_margin_pct", "operating_margin_pct", "net_margin_pct", "gross_margin_yoy_change_pp", "operating_margin_yoy_change_pp", "net_margin_yoy_change_pp", "gross_margin_pct_source", "operating_margin_pct_source", "provenance", "numerator"})

EXCLUDED_FIELDS = _OMIT


DYNAMIC_FIELDS = (re.compile(r"(?:gross|operating|net)_margin_pct(?:_yoy_change)?"),)


def contract_key(key: object, *, parent: str = "") -> bool:
    if not isinstance(key, str):
        return False
    if key in INCLUDED_FIELDS:
        return True
    return parent == "provenance" and any(pattern.fullmatch(key) for pattern in DYNAMIC_FIELDS)


def allowed_unavailable(key: object) -> bool:
    if not isinstance(key, str):
        return False
    parts = [part for part in re.split(r"[.\[\]]+", key) if part and not part.isdigit()]
    if not parts:
        return False
    return all(contract_key(part) or part == "operating_cash_flow" for part in parts)


def _compact_fundamentals(findings: Mapping) -> dict:
    """Keep distinct calculation inputs while avoiding repeated financial facts."""
    result = dict(findings)
    profitability = result.get("profitability")
    if not isinstance(profitability, Mapping):
        return result
    provenance = profitability.get("provenance")
    if not isinstance(provenance, Mapping):
        return result
    profitability = dict(profitability)
    profitability.pop("provenance", None)
    identity_fields = ("value", "unit", "start", "end", "filed_on", "observed_on", "source", "basis")
    def identity(item):
        return tuple(value if isinstance(value, (str, int, float, bool, type(None))) else repr(value)
                     for value in (item.get(field) for field in identity_fields))
    existing = set()
    growth = result.get("growth")
    if isinstance(growth, Mapping):
        for name in ("revenue", "prior_revenue"):
            item = growth.get(name)
            if isinstance(item, Mapping):
                existing.add(("revenue", identity(item)))
    inputs = {}
    for metric, group in provenance.items():
        if not isinstance(group, Mapping):
            continue
        for role, item in group.items():
            if not isinstance(item, Mapping):
                continue
            semantic = "revenue" if role == "revenue" else metric.split("_margin", 1)[0] + " profit or income"
            marker = (semantic, identity(item))
            if marker in existing:
                continue
            existing.add(marker)
            inputs[f"{_label(metric)} {role}"] = dict(item)
    if inputs:
        profitability["calculation inputs"] = inputs
    result["profitability"] = profitability
    return result


def _compact_growth(findings: dict) -> dict:
    """Share only metadata that is identical on both facts of a period."""
    growth = findings.get("growth")
    if not isinstance(growth, Mapping):
        return findings
    growth = dict(growth)
    for group_name, keys in (("current observations", ("revenue", "eps")),
                             ("prior observations", ("prior_revenue", "prior_eps"))):
        records = [growth.get(key) for key in keys]
        if not all(isinstance(record, Mapping) for record in records):
            continue
        common = {field: records[0][field] for field in ("start", "end", "filed_on", "observed_on", "source", "basis")
                  if records[0].get(field) is not None and records[0].get(field) == records[1].get(field)}
        if not common:
            continue
        group = dict(common)
        for key, record in zip(keys, records, strict=True):
            group[key] = {field: value for field, value in record.items() if field not in common}
            growth.pop(key)
        growth[group_name] = group
    result = dict(findings)
    result["growth"] = growth
    return result




def prepare(findings):
    return _compact_growth(_compact_fundamentals(findings))


def render_group(key, value):
    return _render_mapping(value, _label(key), analyst="fundamentals", compact_number=compact_number, number_key=number_key)


def additional_lines(findings, original):
    return []


def compact_number(key):
    return key.endswith(("_pct", "_pp"))


def number_key(key, label):
    return key
