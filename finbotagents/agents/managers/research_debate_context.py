"""Render structured and legacy debate history for the research manager."""

import re
from collections.abc import Mapping

_HISTORY_HEADER = re.compile(
    r"(?m)^(?:###\s*(?:(?P<initial>Initial thesis|İlk tez)|"
    r"(?P<round>\d+)\.\s*(?P<markdown_side>Bull|Bear)(?:'s|'ın|'un)\s*"
    r"(?P<markdown_phase>response|update|itirazı|görüşündeki değişiklik))\s*$|"
    r"(?:(?:Round\s+(?P<inline_round>\d+),\s*)?(?P<inline_side>Bull|Bear)\s+"
    r"(?P<inline_phase>initial thesis|response|update)(?:\s*\(round unknown\))?:[ \t]*)"
    r")",
    re.IGNORECASE,
)


def _normalized_message(value: str) -> str:
    return " ".join(value.split())


def _history_messages(history: str) -> set[tuple[str, str, int | None, str]]:
    """Read recognized complete message blocks; never infer from substrings."""
    matches = list(_HISTORY_HEADER.finditer(history))
    result = set()
    initial_count = 0
    for index, match in enumerate(matches):
        body = history[
            match.end() : matches[index + 1].start() if index + 1 < len(matches) else len(history)
        ].strip()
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
            phase = (
                "initial"
                if phase == "initial thesis"
                else "response"
                if phase in ("response", "itirazı")
                else "update"
            )
            number_text = match.group("round") or match.group("inline_round")
            number = int(number_text) if number_text else None
        result.add((side, phase, number, _normalized_message(body)))
    return result


def _legacy_messages(history, rounds):
    known = _history_messages(history)
    # A complete, recognized single-round legacy history establishes that its
    # response/update blocks correspond to the top-level fields. In incomplete
    # or multi-round histories a missing round remains ambiguous.
    known_rounds = {number for _, _, number, _ in known if number is not None}
    if not rounds and len(known_rounds) == 1:
        candidate = next(iter(known_rounds))
        roles = {(side, phase) for side, phase, number, _ in known if number == candidate}
        initials = {side for side, phase, _, _ in known if phase == "initial"}
        if initials == {"bull", "bear"} and roles == {
            (side, phase) for side in ("bull", "bear") for phase in ("response", "update")
        }:
            known.update(
                {
                    (side, phase, None, body)
                    for side, phase, number, body in known
                    if number == candidate
                }
            )
    return known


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
                if not isinstance(prior, str) or _normalized_message(prior) != _normalized_message(
                    value
                ):
                    messages.append((side, phase, None, value))
    incomplete = (
        not rounds
        or not all(debate.get(side + "_initial") for side in ("bull", "bear"))
        or any(
            not isinstance(item, Mapping)
            or any(
                not item.get(f"{side}_{phase}")
                for phase in ("response", "update")
                for side in ("bull", "bear")
            )
            for item in rounds
        )
    )
    history = debate.get("history")
    parts = []
    known = set()
    if incomplete and isinstance(history, str) and history.strip():
        parts.append(history)
        known = _legacy_messages(history, rounds)
    for side, phase, number, value in messages:
        if (side, phase, number, _normalized_message(value)) in known:
            continue
        if phase == "initial":
            label = f"{side.title()} initial thesis"
        elif number is None:
            label = f"{side.title()} {phase} (round unknown)"
        else:
            label = f"Round {number}, {side.title()} {phase}"
        parts.append(f"{label}:\n{value}")
    return "\n\n".join(parts) or "Debate unavailable."
