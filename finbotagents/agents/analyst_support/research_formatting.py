"""Shared, deterministic Research Manager context formatting."""

import math
import re
from collections.abc import Mapping

_OMIT = frozenset({
    "schema_version", "analyst", "symbol", "analysis_date", "horizon", "summary",
    "additional_summaries", "source_url", "alternate_source_urls", "alternate_headlines",
    "raw", "raw_response", "error", "error_details", "provider_metadata", "series_id",
    "tag", "precision", "form", "accession", "accession_number", "completed_bars",
    "body", "content", "text", "link", "url", "description", "coverage_note",
})

_ARTICLE_FIELDS = frozenset({"headline", "published_at", "updated_at", "publisher", "provider_topics", "source_groups"})

_COMMON = frozenset({"status", "source", "currency", "unit", "value", "start", "end", "filed_on", "observed_on", "period_type", "period_end", "period_start", "basis", "method", "items", "coverage", "note"})


def _format_number(value: object, key: str = "", *, compact_number=None) -> str | None:
    if value is None:
        return "unknown"
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float)):
        compact = compact_number(key) if compact_number else False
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


def _render_mapping(value: Mapping, label: str, depth: int = 0, *, article: bool = False, analyst: str = "market", compact_number=None, number_key=None) -> list[str]:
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
        numeric_key = number_key(key, label) if number_key else key
        rendered = _format_number(item, numeric_key, compact_number=compact_number)
        if rendered is not None:
            scalar.append(f"{_label(key)}: {rendered}")
        elif isinstance(item, (Mapping, list)):
            children.append((key, item))
    indent = "  " * depth
    lines = [f"{indent}- {label}" + (": " + "; ".join(scalar) if scalar else "")]
    for key, item in children:
        child_label = _label(key)
        if isinstance(item, Mapping):
            lines.extend(_render_mapping(item, child_label, depth + 1, analyst=analyst, compact_number=compact_number, number_key=number_key))
        elif item:
            simple = [_scalar(part) for part in item]
            if all(part is not None for part in simple):
                lines.append(f"{'  ' * (depth + 1)}- {child_label}: " + ", ".join(simple))
            else:
                for index, part in enumerate(item, 1):
                    if isinstance(part, Mapping):
                        lines.extend(_render_mapping(part, f"{child_label} {index}", depth + 1,
                                                     article=key == "items" and label in {"instrument news", "sector news"}, analyst=analyst, compact_number=compact_number, number_key=number_key))
                    elif (text := _scalar(part)) is not None:
                        lines.append(f"{'  ' * (depth + 1)}- {child_label} {index}: {text}")
    return lines


def _sanitize(value: object, contract, *, parent: str = "") -> object:
    if isinstance(value, Mapping):
        return {key: _sanitize(item, contract, parent=key) for key, item in value.items()
                if contract(key, parent=parent)}
    if isinstance(value, list):
        return [_sanitize(item, contract, parent=parent) for item in value]
    return value


def _availability_lines(missing: object, allowed_key) -> list[str]:
    if not isinstance(missing, Mapping):
        return []
    groups = {"Unavailable": [], "Unreliable": [], "Not meaningful": [], "Not applicable": []}
    for key, reason in missing.items():
        if not isinstance(key, str):
            continue
        if not allowed_key(key):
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



def render_findings(name, data, status, presentation):
    """Render one analyst section using its explicit presentation contract."""
    if status == "not selected" or not isinstance(data, Mapping) or not data:
        return f"### {name.title()}\nStatus: {status}"
    lines = [f"### {name.title()}", f"Status: {_text(status)}"]
    meta = {key: value for key, value in data.items() if key not in {"findings", "status", "unavailable"} and presentation.contract_key(key)}
    if meta:
        lines.extend(_render_mapping(_sanitize(meta, presentation.contract_key), "Context", analyst=name, compact_number=presentation.compact_number, number_key=presentation.number_key))
    original = data.get("findings")
    if isinstance(original, Mapping):
        findings = presentation.prepare(_sanitize(original, presentation.contract_key))
        for key, value in findings.items():
            if not _allowed(key):
                continue
            if isinstance(value, Mapping):
                lines.extend(presentation.render_group(key, value))
            elif isinstance(value, list):
                lines.extend(_render_mapping({str(key): value}, "Data", analyst=name, compact_number=presentation.compact_number, number_key=presentation.number_key))
            elif (scalar := _format_number(value, key, compact_number=presentation.compact_number)) is not None:
                lines.append(f"- {_label(key)}: {scalar}")
        lines.extend(presentation.additional_lines(findings, original))
    lines.extend(_availability_lines(data.get("unavailable"), presentation.allowed_unavailable))
    return "\n".join(lines)


def matches_contract(key, included, dynamic):
    return isinstance(key, str) and (
        key in included or any(pattern.fullmatch(key) for pattern in dynamic)
    )
