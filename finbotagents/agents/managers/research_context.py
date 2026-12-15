"""Render the analysts' selected evidence and the research debate without I/O."""
from __future__ import annotations

import math
import re
from collections.abc import Mapping

ANALYSTS = ("market", "fundamentals", "macro", "news")
_OMIT = frozenset({
    "schema_version", "analyst", "symbol", "analysis_date", "horizon", "summary",
    "additional_summaries", "source_url", "alternate_source_urls", "alternate_headlines",
    "raw", "raw_response", "error", "error_details", "provider_metadata", "series_id",
    "tag", "precision", "form", "accession", "accession_number", "completed_bars",
    "body", "content", "text", "link", "url", "description", "coverage_note",
})
_ARTICLE_FIELDS = frozenset({"headline", "published_at", "updated_at", "publisher", "provider_topics", "source_groups"})


# These are the current analyst-to-manager presentation contracts. New provider
# fields require an explicit decision here before they can enter the prompt.
_COMMON = frozenset({"status", "source", "currency", "unit", "value", "start", "end", "filed_on", "observed_on", "period_type", "period_end", "period_start", "basis", "method", "items", "coverage", "note"})
_MARKET = _COMMON | frozenset({"last_completed_candle_date", "adjustment", "close", "sma", "ema", "price_to_ma_pct", "fast_vs_slow_pct", "macd", "signal", "histogram", "histogram_abs_change_3_bars", "change_5_bars_points", "atr_pct", "roc_pct", "middle", "upper", "lower", "zones", "side", "lookback_bars_used", "formation_date", "contact_count"})
_FUNDAMENTALS = _COMMON | frozenset({"guidance", "growth", "profitability", "liquidity", "cash_flow", "valuation", "price_targets", "latest_quarter", "latest_available_standalone_quarter", "revenue", "prior_revenue", "eps", "prior_eps", "eps_change_absolute", "eps_transition", "revenue_growth_yoy_pct", "eps_growth_yoy_pct", "fiscal_year_weeks", "period_status", "fiscal_period", "period_end_candidates", "metric", "low", "high", "mean", "median", "current", "target_currency", "reference_price_date", "reference_price_date_status", "median_vs_reference_pct", "current_ratio", "Cash and Equivalents", "Current Assets", "Current Liabilities", "Operating Cash Flow", "Capital Expenditure", "reported_free_cash_flow", "prior_reported_free_cash_flow", "reported_free_cash_flow_change", "reported_free_cash_flow_growth_yoy_pct", "derived_free_cash_flow", "prior_derived_free_cash_flow", "derived_free_cash_flow_change", "derived_free_cash_flow_growth_yoy_pct", "free_cash_flow_growth_yoy_pct", "free_cash_flow_transition", "derived_free_cash_flow_transition", "free_cash_flow_growth_method", "derived_free_cash_flow_growth_method", "statement_period_end", "reported_fcf_period_end", "comparison_period_end", "forward_pe", "trailing_pe", "roe_pct", "debt_to_equity_pct", "gross_margin_pct", "operating_margin_pct", "net_margin_pct", "gross_margin_yoy_change_pp", "operating_margin_yoy_change_pp", "net_margin_yoy_change_pp", "gross_margin_pct_source", "operating_margin_pct_source", "provenance", "numerator"})
_MACRO = _COMMON | frozenset({"cpi", "core_pce", "fed_funds_rate", "treasury_10y", "unemployment", "yield_curve", "observation_date", "vintage_date", "frequency", "observation_unit", "observation_value", "value_pct", "spread_bps", "inverted", "mom_pct", "yoy_pct", "reference_dates", "reference_observations", "date", "value_in_observation_unit"})
_NEWS = _COMMON | _ARTICLE_FIELDS | frozenset({"instrument_news", "sector_news", "social_reaction", "insider_sales", "requested_start", "requested_end", "returned_article_count", "duplicate_article_count", "article_count", "first_article_at", "last_article_at", "discarded_records", "invalid_publication_dates", "updated_after_analysis", "window_days", "transaction_count", "known_unique_sellers", "currencies", "currency_assumed", "total_shares", "missing_shares_records", "reported_sale_value", "missing_value_records", "priced_records", "weighted_average_price", "latest_transaction_date", "population", "eligible_message_count", "bullish_count", "bearish_count", "bullish_ratio_pct", "bearish_ratio_pct", "first_observation_at", "last_observation_at", "partial_fetch", "invalid_filing_date", "invalid_transaction_date"})
_FIELDS = {"market": _MARKET, "fundamentals": _FUNDAMENTALS, "macro": _MACRO, "news": _NEWS}
_MARKET_DYNAMIC = re.compile(r"(?:\d+|(?:rsi|rvol|adx|atr|obv_change)_\d+|macd_\d+_\d+_\d+|bollinger_\d+_\d+|slope_\d+_bars_pct)")
_MACRO_DYNAMIC = re.compile(r"(?:change_\d+m_(?:bps|pp)|yoy_change_\d+m_pp)")


def _contract_key(name: str, key: object, *, parent: str = "") -> bool:
    if not isinstance(key, str):
        return False
    if key in _FIELDS[name]:
        return True
    if name == "market":
        return bool(_MARKET_DYNAMIC.fullmatch(key))
    if name == "macro":
        return bool(_MACRO_DYNAMIC.fullmatch(key))
    # Provenance keys refer to the known margin calculation and its YoY input.
    if name == "fundamentals" and parent == "provenance":
        return bool(re.fullmatch(r"(?:gross|operating|net)_margin_pct(?:_yoy_change)?", key))
    return False


def _sanitize(value: object, name: str, *, parent: str = "") -> object:
    if isinstance(value, Mapping):
        return {key: _sanitize(item, name, parent=key) for key, item in value.items()
                if _contract_key(name, key, parent=parent)}
    if isinstance(value, list):
        return [_sanitize(item, name, parent=parent) for item in value]
    return value


def _metadata_error(name: str, data: object, state: Mapping) -> str | None:
    if not isinstance(data, Mapping):
        return None
    from finbotagents.dataflows.symbols import normalize_symbol
    pairs = (("analyst", name), ("symbol", state.get("company_of_interest")),
             ("analysis_date", state.get("trade_date")), ("horizon", state.get("analysis_horizon")))
    labels = {"analyst": "analyst", "symbol": "symbol", "analysis_date": "analysis date", "horizon": "horizon"}
    for field, expected in pairs:
        actual = data.get(field)
        if actual is None or expected is None:
            continue
        if not isinstance(actual, str) or not isinstance(expected, str):
            return labels[field]
        left, right = actual.strip(), expected.strip()
        if field == "symbol":
            left, right = normalize_symbol(left), normalize_symbol(right)
        elif field == "analyst":
            left, right = left.casefold(), right.casefold()
        if left != right:
            return labels[field]
    return None


def _format_number(value: object, name: str, key: str = "") -> str | None:
    if value is None:
        return "unknown"
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float)):
        compact = (name == "macro" and (key.endswith(("_pct", "_pp", "_bps")) or key.startswith("change_")))
        compact |= name == "fundamentals" and key.endswith(("_pct", "_pp"))
        compact |= name == "market" and bool(re.fullmatch(r"(?:rsi|adx)_\d+", key))
        if compact and isinstance(value, float):
            rounded = f"{value:.2f}".rstrip("0").rstrip(".")
            if value and float(rounded) == 0:
                return format(value, ".6g")
            return rounded
        return str(value)
    if isinstance(value, str):
        return _text(value)
    return None

def _text(value: object) -> str:
    # All external text remains on a single data line; it cannot open a section.
    return re.sub(r"\s+", " ", str(value)).strip().replace("<", "‹").replace(">", "›")


def _label(key: object) -> str:
    name = _text(key)
    for suffix, unit in (("_pct", " (%)"), ("_bps", " (basis points)"), ("_pp", " (percentage points)")):
        if name.endswith(suffix):
            return name[:-len(suffix)].replace("_", " ") + unit
    return name.replace("_", " ")


def _scalar(value: object) -> str | None:
    if value is None:
        return "unknown"
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float, str)):
        return _text(value)
    return None


def _allowed(key: object) -> bool:
    return isinstance(key, str) and key not in _OMIT and not key.endswith(("_url", "_urls"))


def _render_mapping(value: Mapping, label: str, depth: int = 0, *, article: bool = False, analyst: str = "market") -> list[str]:
    """Group each record's scalar fields while retaining nested period boundaries."""
    scalar = []
    children = []
    for key, item in value.items():
        # Reference observations already carry their dates; avoid printing the
        # same dates twice when every referenced point is available.
        if key == "reference_dates" and isinstance(item, Mapping) and isinstance(value.get("reference_observations"), Mapping):
            observations = value["reference_observations"]
            if all(isinstance(observations.get(metric), list) and
                   {str(row.get("date")) for row in observations[metric] if isinstance(row, Mapping)} ==
                   set(map(str, dates if isinstance(dates, list) else [dates]))
                   for metric, dates in item.items()):
                continue
        if key == "discarded_records" and isinstance(item, Mapping) and not any(item.values()):
            continue
        if not _allowed(key) or (article and key not in _ARTICLE_FIELDS):
            continue
        number_key = "adx_14" if analyst == "market" and key == "value" and re.fullmatch(r"adx \d+", label) else key
        rendered = _format_number(item, analyst, number_key)
        if rendered is not None:
            scalar.append(f"{_label(key)}: {rendered}")
        elif isinstance(item, (Mapping, list)):
            children.append((key, item))
    indent = "  " * depth
    lines = [f"{indent}- {label}" + (": " + "; ".join(scalar) if scalar else "")]
    for key, item in children:
        child_label = _label(key)
        if isinstance(item, Mapping):
            lines.extend(_render_mapping(item, child_label, depth + 1, analyst=analyst))
        elif item:
            simple = [_scalar(part) for part in item]
            if all(part is not None for part in simple):
                lines.append(f"{'  ' * (depth + 1)}- {child_label}: " + ", ".join(simple))
            else:
                for index, part in enumerate(item, 1):
                    if isinstance(part, Mapping):
                        lines.extend(_render_mapping(part, f"{child_label} {index}", depth + 1,
                                                     article=key == "items" and label in {"instrument news", "sector news"}, analyst=analyst))
                    elif (text := _scalar(part)) is not None:
                        lines.append(f"{'  ' * (depth + 1)}- {child_label} {index}: {text}")
    return lines


def _market_zones(findings: Mapping) -> list[str]:
    zones = findings.get("zones")
    close = findings.get("close")
    if not isinstance(zones, Mapping) or not isinstance(zones.get("items"), list):
        return []
    if isinstance(close, bool) or not isinstance(close, (int, float)) or not math.isfinite(close) or close <= 0:
        return []
    lines = []
    for i, zone in enumerate(zones["items"], 1):
        if not isinstance(zone, Mapping):
            continue
        lo, hi = zone.get("lower"), zone.get("upper")
        if any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) for x in (lo, hi)) or lo > hi:
            continue
        position = "below" if close < lo else "above" if close > hi else "inside"
        # Distance is to the closest boundary; inside has zero distance.
        distance = lo - close if close < lo else close - hi if close > hi else 0
        lines.append(f"- Zone {i} price position: {position}; distance to zone: {distance:.12g}; distance: {distance / close * 100:.12g}% of reference price")
    return lines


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


# Unavailable paths are generated from indicator spec names, which differ
# from the compact names used for successful findings.
_MARKET_UNAVAILABLE = re.compile(
    r"(?:close_\d+_(?:sma|ema)|(?:macd|macds|macdh)_\d+,\d+,\d+|"
    r"(?:rsi|atr|rvol|adx|roc|obv_change)_\d+|"
    r"bollinger_(?:middle|upper|lower)_\d+_\d+)(?:_lag_\d+)?"
)


def _is_allowed_unavailable_key(name: str, key: object) -> bool:
    if not isinstance(key, str):
        return False
    parts = [part for part in re.split(r"[.\[\]]+", key) if part and not part.isdigit()]
    if not parts:
        return False
    def known(part):
        return (_contract_key(name, part) or
                (name == "market" and (part == "market_data" or bool(_MARKET_UNAVAILABLE.fullmatch(part)))) or
                (name == "macro" and part == "latest_observation") or
                (name == "fundamentals" and part == "operating_cash_flow"))
    return all(known(part) for part in parts)


def _availability_lines(missing: object, name: str) -> list[str]:
    if not isinstance(missing, Mapping):
        return []
    groups = {"Unavailable": [], "Unreliable": [], "Not meaningful": [], "Not applicable": []}
    for key, reason in missing.items():
        if not isinstance(key, str):
            continue
        if not _is_allowed_unavailable_key(name, key):
            continue
        safe_reason = reason if isinstance(reason, str) and re.fullmatch(r"[a-z0-9_]{1,80}", reason) else "reason_unknown"
        if safe_reason in {"nonpositive_prior_value", "zero_base"}:
            category = "Not meaningful"
        elif "not_applicable" in safe_reason or "not_supported_for_instrument" in safe_reason:
            category = "Not applicable"
        elif any(part in safe_reason for part in ("ambiguous", "mismatch", "invalid", "unverified", "could_not_be_verified", "incompatible")):
            category = "Unreliable"
        else:
            category = "Unavailable"
        groups[category].append(f"{_text(key)} ({_label(safe_reason)})")
    return [f"- {category}: " + ", ".join(items) for category, items in groups.items() if items]


def _render_macro_group(name: str, group: Mapping) -> list[str]:
    """Attach each reference observation to the derived metric it qualifies."""
    metadata = ("observation_date", "vintage_date", "frequency", "observation_unit")
    info = [f"{_label(key)}: {_text(group[key])}" for key in metadata if group.get(key) is not None]
    if group.get("reference_observations"):
        info.append("reference values use observation unit")
    lines = [f"- {_label(name)}" + (": " + "; ".join(info) if info else "")]
    references = group.get("reference_observations")
    references = references if isinstance(references, Mapping) else {}
    reference_dates = group.get("reference_dates")
    reference_dates = reference_dates if isinstance(reference_dates, Mapping) else {}
    for key, value in group.items():
        if key in metadata or key in {"reference_observations", "reference_dates"}:
            continue
        formatted = _format_number(value, "macro", key)
        if formatted is None:
            continue
        entries = references.get(key)
        detail = []
        if isinstance(entries, list):
            for item in entries:
                if isinstance(item, Mapping):
                    date_value = _scalar(item.get("date"))
                    number = _format_number(item.get("value_in_observation_unit"), "macro")
                    if number is not None and date_value is not None:
                        detail.append(f"{number} on {date_value}")
        if not detail and key in reference_dates:
            dates = reference_dates[key] if isinstance(reference_dates[key], list) else [reference_dates[key]]
            detail = [_text(date) for date in dates if isinstance(date, str)]
        suffix = " (reference: " + ", ".join(detail) + ")" if detail else ""
        lines.append(f"  - {_label(key)}: {formatted}{suffix}")
    return lines


def render_market_findings(data: object, selected=None, *, status=None) -> str:
    return render_analyst_findings("market", data, selected, status=status)


def render_fundamentals_findings(data: object, selected=None, *, status=None) -> str:
    return render_analyst_findings("fundamentals", data, selected, status=status)


def render_macro_findings(data: object, selected=None, *, status=None) -> str:
    return render_analyst_findings("macro", data, selected, status=status)


def render_news_findings(data: object, selected=None, *, status=None) -> str:
    return render_analyst_findings("news", data, selected, status=status)


def resolve_analyst_status(name: str, data: object, selected=None, *, mismatch=None) -> str:
    """Resolve once so the prompt and report consume the same status."""
    if selected is not None and name not in selected:
        return "not selected"
    if mismatch:
        return "unavailable"
    if not isinstance(data, Mapping) or not data:
        return "unknown"
    status = data.get("status")
    return status if status in ("available", "partial", "unavailable", "not applicable", "unknown") else "unknown"


def render_analyst_findings(name: str, data: object, selected=None, *, status=None) -> str:
    if status is None:
        status = resolve_analyst_status(name, data, selected)
    if status == "not selected" or not isinstance(data, Mapping) or not data:
        return f"### {name.title()}\nStatus: {status}"
    lines = [f"### {name.title()}", f"Status: {_text(status)}"]
    meta = {key: value for key, value in data.items() if key not in {"findings", "status", "unavailable"} and _contract_key(name, key)}
    if meta:
        lines.extend(_render_mapping(_sanitize(meta, name), "Context", analyst=name))
    findings = data.get("findings")
    if isinstance(findings, Mapping):
        findings = _sanitize(findings, name)
        if name == "fundamentals":
            findings = _compact_growth(_compact_fundamentals(findings))
        for key, value in findings.items():
            if not _allowed(key):
                continue
            if isinstance(value, Mapping):
                if name == "macro":
                    lines.extend(_render_macro_group(key, value))
                else:
                    lines.extend(_render_mapping(value, _label(key), analyst=name))
            elif isinstance(value, list):
                lines.extend(_render_mapping({str(key): value}, "Data", analyst=name))
            elif (scalar := _format_number(value, name, key)) is not None:
                lines.append(f"- {_label(key)}: {scalar}")
        if name == "market":
            lines.extend(_market_zones(findings))
        if name == "news":
            notes = []
            original = data.get("findings")
            for group in original.values() if isinstance(original, Mapping) else ():
                note = group.get("coverage_note") if isinstance(group, Mapping) else None
                if isinstance(note, str) and note.strip() and note not in notes:
                    notes.append(note)
            lines.extend(f"- Coverage note: {_text(note)}" for note in notes)
    lines.extend(_availability_lines(data.get("unavailable"), name))
    return "\n".join(lines)


def build_research_context_details(state: Mapping) -> tuple[str, dict[str, str], dict[str, str]]:
    selected = state.get("selected_analysts")
    if not isinstance(selected, (list, tuple, set)):
        selected = None
    sections = {}
    statuses = {}
    renderers = {"market": render_market_findings, "fundamentals": render_fundamentals_findings,
                 "macro": render_macro_findings, "news": render_news_findings}
    for name in ANALYSTS:
        data = state.get(name + "_key_findings")
        mismatch = _metadata_error(name, data, state) if selected is None or name in selected else None
        status = resolve_analyst_status(name, data, selected, mismatch=mismatch)
        statuses[name] = status
        if mismatch:
            reasons = {"analyst": "Findings belong to a different analyst.",
                       "analysis date": "Findings date does not match the requested analysis date.",
                       "symbol": "Findings symbol does not match the requested instrument.",
                       "horizon": "Findings horizon does not match the selected horizon."}
            sections[name] = f"### {name.title()}\nStatus: {status}\nReason: {reasons[mismatch]}"
        else:
            sections[name] = renderers[name](data, selected, status=status)
    horizon = state.get("analysis_horizon")
    news = state.get("news_key_findings")
    if isinstance(news, Mapping) and news and not _metadata_error("news", news, state) and (selected is None or "news" in selected):
        findings = news.get("findings") if isinstance(news.get("findings"), Mapping) else {}
        unavailable = news.get("unavailable") if isinstance(news.get("unavailable"), Mapping) else {}
        if horizon in ("medium_3m", "long_12m") and "social_reaction" not in findings and "social_reaction" not in unavailable:
            sections["news"] += "\n- Social reaction: outside the selected horizon's coverage"
        if state.get("company_of_interest") and state.get("asset_type"):
            from finbotagents.agents.analyst_support.news_findings import (
                supports_insider_data,
                supports_sector_news,
            )
            if "insider_sales" not in findings and "insider_sales" not in unavailable and not supports_insider_data(state):
                sections["news"] += "\n- Insider sales: not applicable to this instrument"
            if "sector_news" not in findings and "sector_news" not in unavailable and not supports_sector_news(state):
                sections["news"] += "\n- Sector news: not applicable to this instrument"
    return "\n\n".join(sections.values()), sections, statuses


def build_research_context(state: Mapping) -> tuple[str, dict[str, str]]:
    context, sections, _ = build_research_context_details(state)
    return context, sections


_HISTORY_HEADER = re.compile(
    r"(?m)^(?:###\s*(?:(?P<initial>Initial thesis|İlk tez)|"
    r"(?P<round>\d+)\.\s*(?P<markdown_side>Bull|Bear)(?:'s|'ın|'un)\s*"
    r"(?P<markdown_phase>response|update|itirazı|görüşündeki değişiklik))\s*$|"
    r"(?:(?:Round\s+(?P<inline_round>\d+),\s*)?(?P<inline_side>Bull|Bear)\s+"
    r"(?P<inline_phase>initial thesis|response|update)(?:\s*\(round unknown\))?:[ \t]*)"
    r")", re.IGNORECASE,
)


def _normalized_message(value: str) -> str:
    return " ".join(value.split())


def _history_messages(history: str) -> set[tuple[str, str, int | None, str]]:
    """Read recognized complete message blocks; never infer from substrings."""
    matches = list(_HISTORY_HEADER.finditer(history))
    result = set()
    initial_count = 0
    for index, match in enumerate(matches):
        body = history[match.end():matches[index + 1].start() if index + 1 < len(matches) else len(history)].strip()
        if not body:
            continue
        if match.group("initial"):
            if initial_count >= 2:
                continue
            side, phase, number = ("bull" if initial_count == 0 else "bear"), "initial", None
            initial_count += 1
        else:
            side = (match.group("markdown_side") or match.group("inline_side")).lower()
            phase = (match.group("markdown_phase") or match.group("inline_phase")).lower()
            phase = "initial" if phase == "initial thesis" else "response" if phase in ("response", "itirazı") else "update"
            number_text = match.group("round") or match.group("inline_round")
            number = int(number_text) if number_text else None
        result.add((side, phase, number, _normalized_message(body)))
    return result


def render_debate_context(debate: object) -> str:
    if not isinstance(debate, Mapping):
        return "Debate unavailable."
    rounds = debate.get("rounds")
    rounds = rounds if isinstance(rounds, list) else []
    messages = []
    for side in ("bull", "bear"):
        value = debate.get(side + "_initial")
        if isinstance(value, str) and value.strip():
            messages.append((side, "initial", None, value))
    for number, item in enumerate(rounds, 1):
        if isinstance(item, Mapping):
            for phase in ("response", "update"):
                for side in ("bull", "bear"):
                    value = item.get(f"{side}_{phase}")
                    if isinstance(value, str) and value.strip():
                        messages.append((side, phase, number, value))
    # The runtime top-level fields mirror the latest round, not the other
    # side's messages or an arbitrary earlier round.
    latest = rounds[-1] if rounds and isinstance(rounds[-1], Mapping) else {}
    for phase in ("response", "update"):
        for side in ("bull", "bear"):
            value = debate.get(f"{side}_{phase}")
            if isinstance(value, str) and value.strip():
                prior = latest.get(f"{side}_{phase}")
                if not isinstance(prior, str) or _normalized_message(prior) != _normalized_message(value):
                    messages.append((side, phase, None, value))
    incomplete = (not rounds or not all(debate.get(side + "_initial") for side in ("bull", "bear")) or
                  any(not isinstance(item, Mapping) or any(not item.get(f"{side}_{phase}") for phase in ("response", "update") for side in ("bull", "bear")) for item in rounds))
    history = debate.get("history")
    parts = []
    known = set()
    if incomplete and isinstance(history, str) and history.strip():
        parts.append(history)
        known = _history_messages(history)
    # A complete, recognized single-round legacy history establishes that its
    # response/update blocks correspond to the top-level fields. In incomplete
    # or multi-round histories a missing round remains ambiguous.
    known_rounds = {number for _, _, number, _ in known if number is not None}
    single_legacy_round = None
    if not rounds and len(known_rounds) == 1:
        candidate = next(iter(known_rounds))
        roles = {(side, phase) for side, phase, number, _ in known if number == candidate}
        initials = {side for side, phase, _, _ in known if phase == "initial"}
        if initials == {"bull", "bear"} and roles == {
            (side, phase) for side in ("bull", "bear") for phase in ("response", "update")
        }:
            single_legacy_round = candidate
    emitted = set()
    for side, phase, number, value in messages:
        normalized = _normalized_message(value)
        identity = (side, phase, number, normalized)
        legacy_identity = (side, phase, single_legacy_round, normalized)
        if (identity in known or identity in emitted or
                (number is None and phase != "initial" and single_legacy_round is not None
                 and legacy_identity in known)):
            continue
        emitted.add(identity)
        if phase == "initial":
            label = f"{side.title()} initial thesis"
        elif number is None:
            label = f"{side.title()} {phase} (round unknown)"
        else:
            label = f"Round {number}, {side.title()} {phase}"
        parts.append(f"{label}:\n{value}")
    return "\n\n".join(parts) or "Debate unavailable."
