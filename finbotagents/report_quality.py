"""Shared evidence checks for report delivery and decision memory."""


def evidence_statuses(state, selected):
    return {
        name: (state.get(name + "_key_findings") or {}).get("status", "unavailable")
        for name in selected
    }


def report_quality(state, selected, *, review=False, warnings=()):
    if review:
        return "needs_review"
    if warnings or any(not (state.get(name + "_report") or "").strip() for name in selected):
        return "partial"
    # Legacy results can predate structured findings. Explicit failures always count.
    statuses = evidence_statuses(state, selected)
    if any(name + "_key_findings" in state for name in selected) and any(
        status not in {"available", "partial"} for status in statuses.values()
    ):
        return "partial"
    return "complete"
