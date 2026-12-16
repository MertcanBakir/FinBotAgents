"""Macro presentation contract for Research Manager context."""

import re
from collections.abc import Mapping

from finbotagents.agents.analyst_support.research_formatting import (
    _COMMON,
    _OMIT,
    _format_number,
    _label,
    _scalar,
    _text,
)

INCLUDED_FIELDS = _COMMON | frozenset({"cpi", "core_pce", "fed_funds_rate", "treasury_10y", "unemployment", "yield_curve", "observation_date", "vintage_date", "frequency", "observation_unit", "observation_value", "value_pct", "spread_bps", "inverted", "mom_pct", "yoy_pct", "reference_dates", "reference_observations", "date", "value_in_observation_unit"})

EXCLUDED_FIELDS = _OMIT

_MACRO_DYNAMIC = re.compile(r"(?:change_\d+m_(?:bps|pp)|yoy_change_\d+m_pp)")


DYNAMIC_FIELDS = (_MACRO_DYNAMIC,)


def contract_key(key: object, *, parent: str = "") -> bool:
    if not isinstance(key, str):
        return False
    if key in INCLUDED_FIELDS:
        return True
    return any(pattern.fullmatch(key) for pattern in DYNAMIC_FIELDS)


def allowed_unavailable(key: object) -> bool:
    if not isinstance(key, str):
        return False
    parts = [part for part in re.split(r"[.\[\]]+", key) if part and not part.isdigit()]
    if not parts:
        return False
    return all(contract_key(part) or part == "latest_observation" for part in parts)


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
        formatted = _format_number(value, key, compact_number=compact_number)
        if formatted is None:
            continue
        entries = references.get(key)
        detail = []
        if isinstance(entries, list):
            for item in entries:
                if isinstance(item, Mapping):
                    date_value = _scalar(item.get("date"))
                    number = _format_number(item.get("value_in_observation_unit"), compact_number=compact_number)
                    if number is not None and date_value is not None:
                        detail.append(f"{number} on {date_value}")
        if not detail and key in reference_dates:
            dates = reference_dates[key] if isinstance(reference_dates[key], list) else [reference_dates[key]]
            detail = [_text(date) for date in dates if isinstance(date, str)]
        suffix = " (reference: " + ", ".join(detail) + ")" if detail else ""
        lines.append(f"  - {_label(key)}: {formatted}{suffix}")
    return lines




def prepare(findings):
    return findings


def render_group(key, value):
    return _render_macro_group(key, value)


def additional_lines(findings, original):
    return []


def compact_number(key):
    return key.endswith(("_pct", "_pp", "_bps")) or key.startswith("change_")


def number_key(key, label):
    return key
