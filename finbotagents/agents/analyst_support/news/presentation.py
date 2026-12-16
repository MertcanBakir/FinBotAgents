"""News presentation contract for Research Manager context."""

import re

from finbotagents.agents.analyst_support.research_formatting import (
    _ARTICLE_FIELDS,
    _COMMON,
    _OMIT,
    _label,
    _render_mapping,
    _text,
)

INCLUDED_FIELDS = _COMMON | _ARTICLE_FIELDS | frozenset({"instrument_news", "sector_news", "social_reaction", "insider_sales", "requested_start", "requested_end", "returned_article_count", "duplicate_article_count", "article_count", "first_article_at", "last_article_at", "discarded_records", "invalid_publication_dates", "updated_after_analysis", "window_days", "transaction_count", "known_unique_sellers", "currencies", "currency_assumed", "total_shares", "missing_shares_records", "reported_sale_value", "missing_value_records", "priced_records", "weighted_average_price", "latest_transaction_date", "population", "eligible_message_count", "bullish_count", "bearish_count", "bullish_ratio_pct", "bearish_ratio_pct", "first_observation_at", "last_observation_at", "partial_fetch", "invalid_filing_date", "invalid_transaction_date"})

INCLUDED_FIELDS = INCLUDED_FIELDS | frozenset({"coverage_note"})
EXCLUDED_FIELDS = _OMIT - {"coverage_note"}


def contract_key(key: object, *, parent: str = "") -> bool:
    if not isinstance(key, str):
        return False
    return key in INCLUDED_FIELDS


def allowed_unavailable(key: object) -> bool:
    if not isinstance(key, str):
        return False
    parts = [part for part in re.split(r"[.\[\]]+", key) if part and not part.isdigit()]
    if not parts:
        return False
    return all(contract_key(part) for part in parts)

ARTICLE_RECORD_FIELDS = _ARTICLE_FIELDS
ARTICLE_GROUPS = frozenset({"instrument_news", "sector_news"})


def classify_field(path):
    """Classify a finding field in its record context; None means undecided."""
    key = path[-1]
    if len(path) >= 4 and path[-4] in ARTICLE_GROUPS and path[-3:-1] == ("items", "[]"):
        if key in ARTICLE_RECORD_FIELDS:
            return "included"
        if key in EXCLUDED_FIELDS:
            return "excluded"
        return None
    if key in EXCLUDED_FIELDS:
        return "excluded"
    return "included" if contract_key(key, parent=path[-2] if len(path) > 1 else "") else None


def coverage_notes(findings):
    """Return only validated notes from known news groups, preserving order."""
    from collections.abc import Mapping

    if not isinstance(findings, Mapping):
        return []
    notes = []
    permitted = {"instrument_news", "sector_news", "social_reaction", "insider_sales"}
    for key, group in findings.items():
        if key not in permitted:
            continue
        note = group.get("coverage_note") if isinstance(group, Mapping) else None
        if isinstance(note, str):
            normalized = _text(note)
            if normalized and normalized not in notes:
                notes.append(normalized)
    return notes


def prepare(findings):
    return findings


def render_group(key, value):
    return _render_mapping(value, _label(key), analyst="news", compact_number=compact_number, number_key=number_key)


def additional_lines(findings, original):
    return [f"- Coverage note: {note}" for note in coverage_notes(original)]


def context_coverage_lines(state, data):
    """Explain horizon and instrument-specific omissions in a validated result."""
    from collections.abc import Mapping

    from finbotagents.agents.analyst_support.news.findings import (
        supports_insider_data,
        supports_sector_news,
    )

    findings = data.get("findings") if isinstance(data.get("findings"), Mapping) else {}
    unavailable = data.get("unavailable") if isinstance(data.get("unavailable"), Mapping) else {}
    lines = []
    if state.get("analysis_horizon") in ("medium_3m", "long_12m") and "social_reaction" not in findings and "social_reaction" not in unavailable:
        lines.append("- Social reaction: outside the selected horizon's coverage")
    if state.get("company_of_interest") and state.get("asset_type"):
        if "insider_sales" not in findings and "insider_sales" not in unavailable and not supports_insider_data(state):
            lines.append("- Insider sales: not applicable to this instrument")
        if "sector_news" not in findings and "sector_news" not in unavailable and not supports_sector_news(state):
            lines.append("- Sector news: not applicable to this instrument")
    return lines


def compact_number(key):
    return False


def number_key(key, label):
    return key
