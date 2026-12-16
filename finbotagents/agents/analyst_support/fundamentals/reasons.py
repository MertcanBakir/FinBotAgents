"""Deterministic reasons calculations for fundamentals findings."""



def _reason(value):
    msg = str(value.get("unavailable", "")) if isinstance(value, dict) else str(value or "")
    if isinstance(value, dict) and value.get("guidance_unavailable"):
        return value.get("guidance_reason", "no_data_or_reason_unknown")
    if "Historical observations are not available" in msg:
        return "historical_data_unavailable"
    if "DATA_UNAVAILABLE" in msg or "retrieved" in msg:
        return "provider_error"
    if "NO_DATA_AVAILABLE" in msg or "No usable data returned" in msg or msg == "No data returned.":
        return "no_data_returned"
    return "no_data_or_reason_unknown"

def _statement_reason(name, evidence, sources):
    method = {
        "income_statement": "get_income_statement",
        "balance_sheet": "get_balance_sheet",
        "cashflow": "get_cashflow",
    }[name]
    if method in evidence.get("errors", {}):
        return "provider_error"
    result = _reason(sources.get(method))
    return result if result != "no_data_or_reason_unknown" else "structured_statement_unavailable"
