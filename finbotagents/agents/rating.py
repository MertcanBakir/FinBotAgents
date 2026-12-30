"""Parse a three-way research decision. Unreadable output requires review."""

from __future__ import annotations

import re
import unicodedata
from typing import NamedTuple

RATINGS = ("Buy", "Hold", "Sell")
RATING_REVIEW = "REVIEW"

_RATING_SET = {r.lower() for r in RATINGS}

# Matches "Rating: X" / "rating - X" / "Rating — **X**" — tolerates markdown
# bold wrappers and any dash or colon a model writes as the separator. "rating"
# must start a word, so "Operating margin: Sell-side" is not a label.
_RATING_LABEL_RE = re.compile(r"(?<![a-z])rating\b[^:\-\u2010-\u2015]*[:\-\u2010-\u2015][\s*]*(\w+)",
                              re.IGNORECASE)

# The decision's own rating line, including Markdown formats ("- **Rating**: X", "**Final Rating**: X", "## Our rating - X"): an
# optional list marker, emphasis and heading marks, and only words naming the
# decision itself before "rating". "Consensus rating: Buy" or "Trader's rating:
# Buy" is someone else's rating.
_OWN_QUALIFIER = r"(?:(?:final|our|overall|my|recommended|updated|revised|new|current)\s+)*"
_RATING_LINE_RE = re.compile(
    r"\s*(?P<item>(?:[-+*\u2022]|\d+[.)])\s+)?[\s*_#]*" + _OWN_QUALIFIER
    + r"rating[^\w:\-\u2010-\u2015]*[:\-\u2010-\u2015][\s*]*(?P<value>\w+)",
    re.IGNORECASE,
)

# A line presenting the scale rather than a decision ("Rating Scale: Buy, ...").
_RATING_SCALE_RE = re.compile(r"rating\s*(scale|options|legend)", re.IGNORECASE)

def _read_rating(text: str) -> str | None:
    """Return REVIEW for conflicting/invalid own labels, None for absent labels.

    Reads an explicit "Rating: X" label (tolerant of markdown bold) in the
    NFKC-normalized text, so fullwidth punctuation like ``Rating：Buy``
    matches as ASCII does: the decision's opening rating line, else its own
    rating lines or, failing those, every label, when they agree.
    """
    if not text:
        return None
    norm = unicodedata.normalize("NFKC", text)

    # The decision is asked to open with its rating, so a first line (after any
    # headings) in that shape is the call. A list item there may also be a quote
    # heading a list of other parties' ratings, so it counts with the decision's
    # other rating lines, which leave out list items; failing those, every label
    # counts. Either way they must agree: ratings that differ, with nothing
    # marking which one is the call, are no call (#1170). Lines presenting the
    # scale itself are a legend the model echoed, not a call.
    lines = [line for line in norm.splitlines() if line.strip() and not _RATING_SCALE_RE.search(line)]
    first = next((line for line in lines if not line.lstrip().startswith("#")
                  or _RATING_LINE_RE.match(line)), "")
    m = _RATING_LINE_RE.match(first)
    own = [m.group("value").capitalize()] if m and m.group("item") else []
    labels = []
    for line in lines:
        m = _RATING_LINE_RE.match(line)
        if m and not m.group("item"):
            own.append(m.group("value").capitalize())
        labels += [v.capitalize() for v in _RATING_LABEL_RE.findall(line) if v.lower() in _RATING_SET]
    # Without a label there is no call to read: a rating word in the prose may be
    # one the text argues against ("not a Sell"), and reading it reports a
    # direction nobody decided.
    if own:
        return own[0] if len(set(own)) == 1 and own[0] in RATINGS else RATING_REVIEW
    if not labels:
        return None
    return labels[0] if len(set(labels)) == 1 else RATING_REVIEW


def extract_rating(text: str) -> str | None:
    """Return a tradeable rating only when the decision is unambiguous."""
    rating = _read_rating(text)
    return rating if rating in RATINGS else None


def parse_rating(text: str) -> str:
    """Keep missing or ambiguous decisions out of tradeable ratings."""
    return _read_rating(text) or RATING_REVIEW


class DecisionResult(NamedTuple):
    rating: str
    warnings: tuple[str, ...] = ()


def resolve_decision(state: dict) -> DecisionResult:
    """Compare research fields only. A Trader action is an independent decision."""
    explicit = state.get("final_rating")
    parsed = _read_rating(state.get("final_trade_decision", ""))
    if explicit is not None and explicit not in (*RATINGS, RATING_REVIEW):
        return DecisionResult(RATING_REVIEW, ("INVALID_EXPLICIT_RATING",))
    rating = explicit if explicit is not None else parsed or RATING_REVIEW
    plan = state.get("research_plan")
    recommendation = (
        plan.get("recommendation") if isinstance(plan, dict) else getattr(plan, "recommendation", None)
    )
    if (
        explicit == RATING_REVIEW
        or (parsed is not None and rating != parsed)
        or (recommendation is not None and recommendation != rating)
    ):
        return DecisionResult(RATING_REVIEW, ("RATING_REQUIRES_REVIEW",))
    return DecisionResult(rating)


def run_rating(final_state: dict) -> str:
    return resolve_decision(final_state).rating


def is_review(signal: str) -> bool:
    """Whether a signal is the non-tradeable REVIEW sentinel (#1170)."""
    return signal == RATING_REVIEW
