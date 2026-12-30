"""Structured output required by the Research Manager and Trader."""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

NO_EXTERNAL_TOOLS = (
    "Use only the evidence provided in this prompt. Do not call external tools "
    "or search the web; if something is missing, say so explicitly."
)


def bind_structured(llm: Any, schema: type, agent_name: str) -> Any | None:
    """Bind the schema if supported by the provider."""
    try:
        return llm.with_structured_output(schema)
    except (NotImplementedError, AttributeError) as exc:
        logger.warning("%s: structured output unavailable (%s)", agent_name, exc)
        return None


def invoke_required_structured(structured_llm, prompt, schema, agent_name):
    """Retry structured generation once and validate each response."""
    if structured_llm is None:
        raise RuntimeError(f"{agent_name} requires structured output support")
    for _ in range(2):
        try:
            result = structured_llm.invoke(prompt)
            return schema.model_validate(result)
        except Exception as exc:
            logger.warning("%s: structured output failed (%s)", agent_name, type(exc).__name__)
    raise RuntimeError(f"{agent_name} could not produce valid structured output")
