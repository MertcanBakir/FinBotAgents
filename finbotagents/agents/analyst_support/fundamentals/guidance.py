"""Deterministic guidance calculations for fundamentals findings."""

import re

from finbotagents.agents.analyst_support.fundamentals.data import _days
from finbotagents.agents.analyst_support.fundamentals.reasons import _reason


def _build_guidance(groups, sources, day, findings, missing):
    if "guidance" in groups:
        company = sources.get("get_company_guidance")
        rows = company.get("guidance", []) if isinstance(company, dict) else []
        rows = [row for row in rows if row.get("filed_on") and row["filed_on"] <= day]
        withdrawal = company.get("withdrawal_filed_on") if isinstance(company, dict) else None
        if not withdrawal and isinstance(company, dict):
            match = re.fullmatch(
                r"Company withdrew guidance in its (\d{4}-\d{2}-\d{2}) release\.",
                str(company.get("guidance_unavailable", "")),
            )
            withdrawal = match.group(1) if match else None
        if (
            not rows
            and withdrawal
            and _days(withdrawal, day) is not None
            and withdrawal <= day
            and isinstance(company.get("withdrawal_source_url"), str)
            and company["withdrawal_source_url"]
        ):
            findings["guidance"] = {
                "status": "withdrawn",
                "source": company.get("source") or "SEC EDGAR",
                "filed_on": withdrawal,
                "source_url": company["withdrawal_source_url"],
            }
        elif rows:
            items = []
            for index, row in enumerate(rows):
                item = {key: value for key, value in row.items() if value is not None}
                if not row.get("currency"):
                    item["currency"] = None
                    missing[f"guidance.items[{index}].currency"] = "currency_could_not_be_verified"
                if "period_ends" in item:
                    item["period_end_candidates"] = item.pop("period_ends")
                items.append(item)
            findings["guidance"] = {"source": company.get("source"), "items": items}
        else:
            missing["guidance"] = _reason(company)
