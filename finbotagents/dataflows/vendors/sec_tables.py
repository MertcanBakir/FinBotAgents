"""Extract guidance tables and quarterly financial facts from releases."""

import re
from datetime import date

from bs4 import BeautifulSoup

from finbotagents.dataflows.vendors import sec_edgar
from finbotagents.dataflows.vendors.sec_parsing import _DATE, _NUMBER, _parse_date


def _table_guidance(html, url, filed):
    """Read explicitly labelled guidance tables; reject ambiguous columns and values."""
    soup = BeautifulSoup(html, "html.parser")
    for table in soup.find_all("table"):
        before = " ".join(table.find_all_previous(string=True, limit=12)[::-1])
        if not re.search(r"\b(?:guidance|outlook)\b", before[-600:], re.I):
            continue
        text = table.get_text(" ", strip=True)
        match = re.search(r"\bFQ([1-4])[- ](20\d{2}|\d{2})\b", text, re.I)
        if not match:
            continue
        quarter, year = int(match[1]), int(match[2])
        year = year + 2000 if year < 100 else year
        records = []
        for row in table.find_all("tr"):
            cells = [
                " ".join(cell.get_text(" ", strip=True).split())
                for cell in row.find_all(["td", "th"], recursive=False)
            ]
            cells = [cell for cell in cells if cell]
            if not cells:
                continue
            label = cells[0].strip().casefold()
            metric = (
                "revenue"
                if label == "revenue"
                else "eps"
                if label in {"diluted earnings per share", "diluted eps"}
                else None
            )
            if not metric:
                continue
            values = []
            for cell in cells[1:]:
                m = re.fullmatch(
                    rf"\$?\s*({_NUMBER})\s*(billion|million)?\s*(?:±|\+/-|plus or minus)\s*\$?\s*({_NUMBER})\s*(billion|million)?",
                    cell,
                    re.I,
                )
                if not m:
                    continue
                scale = {"billion": 1e9, "million": 1e6, "": 1}
                unit = (m[2] or "").lower()
                other = (m[4] or unit).lower()
                if (metric == "revenue" and (not unit or not other)) or (
                    metric == "eps" and (unit or other)
                ):
                    continue
                center = float(m[1].replace(",", "")) * scale[unit]
                margin = float(m[3].replace(",", "")) * scale[other]
                if center >= margin:
                    values.append((center - margin, center + margin, "$" in cell))
            # Revenue must be identical across published columns; EPS basis must
            # be unambiguous and is withheld when column association is unclear.
            if not values:
                continue
            if metric == "eps":
                header = text.casefold()
                if (
                    len(values) != 2
                    or "gaap" not in header
                    or "non-gaap" not in header
                    or header.index("gaap") >= header.index("non-gaap")
                ):
                    continue
                for basis, (low, high, dollars) in zip(("gaap", "normalized"), values, strict=True):
                    records.append(
                        {
                            "metric": metric,
                            "basis": basis,
                            "currency": None,
                            "uses_dollar_sign": dollars,
                            "fiscal_period": f"FY{year}-Q{quarter}",
                            "period_ends": [],
                            "period_type": "quarter",
                            "filed_on": filed,
                            "source_url": url,
                            "low": low,
                            "high": high,
                        }
                    )
                continue
            if len({v[:2] for v in values}) != 1:
                continue
            low, high, dollars = values[0]
            records.append(
                {
                    "metric": metric,
                    "basis": None,
                    "currency": None,
                    "uses_dollar_sign": dollars,
                    "fiscal_period": f"FY{year}-Q{quarter}",
                    "period_ends": [],
                    "period_type": "quarter",
                    "filed_on": filed,
                    "source_url": url,
                    "low": low,
                    "high": high,
                }
            )
        if records:
            return records
    return []

def _capture_fcf_table(soup, capture, url, filed, day, currency, end):
    """Capture annual adjusted FCF only when table periods and units are explicit."""
    for table_index, table in enumerate(soup.find_all("table")):
        text = " ".join(table.stripped_strings)
        if not re.search(r"\badjusted free cash flow\b", text, re.I):
            continue
        prefix = re.split(r"\badjusted free cash flow\b", text, maxsplit=1, flags=re.I)[0]
        if not re.search(r"\byear ended\b", prefix, re.I):
            continue
        if not re.search(r"4th\s+qtr\.?\s+3rd\s+qtr\.?\s+4th\s+qtr\.?\s+year ended", prefix, re.I):
            continue
        context = " ".join(table.find_all_previous(string=True, limit=30)[::-1]) + " " + prefix
        if not re.search(r"\bin millions\b", context, re.I):
            continue
        dates = [_parse_date(match.group()) for match in re.finditer(_DATE, prefix, re.I)]
        dates = [item for item in dates if item]
        if len(dates) != 5 or dates[3] != end or not 330 <= (dates[3] - dates[4]).days <= 400:
            continue
        for tr in table.find_all("tr"):
            cells = [
                " ".join(cell.stripped_strings)
                for cell in tr.find_all(["td", "th"], recursive=False)
            ]
            cells = [cell for cell in cells if cell]
            if not cells or cells[0].casefold().strip() != "adjusted free cash flow":
                continue
            values = []
            for cell in cells[1:]:
                compact = cell.replace(",", "").replace("$", "").strip()
                if re.fullmatch(r"\(?-?\d+(?:\.\d+)?\)?", compact):
                    values.append(
                        float(compact.strip("()")) * (-1 if compact.startswith("(") else 1)
                    )
            if len(values) != 5:
                continue
            records = []
            for period_end, value in zip(dates[3:], values[3:], strict=True):
                revenue = [
                    r
                    for r in capture.get("income_statement", [])
                    if r.get("metric") == "Revenue"
                    and r.get("end") == period_end.isoformat()
                    and r.get("unit") == currency
                    and r.get("filed_on", "9999") <= day
                    and r.get("start")
                    and 300 <= (period_end - date.fromisoformat(r["start"])).days <= 400
                ]
                starts = {r["start"] for r in revenue}
                if len(starts) != 1:
                    break
                records.append(
                    {
                        "value": value * 1e6,
                        "unit": currency,
                        "start": starts.pop(),
                        "end": period_end.isoformat(),
                        "filed_on": filed,
                        "source": "SEC EDGAR",
                        "source_url": url,
                        "tag": "release:adjusted_free_cash_flow",
                        "basis": "adjusted_non_gaap",
                        "verified_definition": f"{url}#table-{table_index}",
                    }
                )
            if len(records) == 2:
                capture.setdefault("reported_fcf", []).extend(records)
                return True
    return False

def _capture_quarterly_release(html, url, filed, day):
    """Capture a directly reported GAAP Q4 table when its period and currency are verified."""
    capture = sec_edgar.statement_capture.get()
    if capture is None:
        return
    soup = BeautifulSoup(html, "html.parser")
    text = " ".join(soup.stripped_strings)
    period = re.search(
        rf"fourth quarter and full year of fiscal\s+(20\d{{2}}).{{0,80}}?ended\s+({_DATE})",
        text,
        re.I,
    )
    if not period or not (end := _parse_date(period[2])) or end.isoformat() > day:
        return
    currencies = {
        row["unit"]
        for row in capture.get("income_statement", [])
        if row.get("metric") == "Revenue"
        and row.get("end") == end.isoformat()
        and row.get("filed_on", "9999") <= day
        and len(row.get("unit", "")) == 3
    }
    if len(currencies) != 1:
        return
    currency = currencies.pop()
    year = int(period[1])
    annual_revenue = [
        row
        for row in capture.get("income_statement", [])
        if row.get("metric") == "Revenue"
        and row.get("end") == end.isoformat()
        and row.get("unit") == currency
        and row.get("start")
        and row.get("filed_on", "9999") <= day
        and 300 <= (end - date.fromisoformat(row["start"])).days <= 400
    ]
    starts = {row["start"] for row in annual_revenue}
    fcf = re.search(
        rf"\b(adjusted free cash flow)\b.{{0,200}}?\$({_NUMBER})\s+(billion|million)\s+for the full year of\s+{year}\b",
        text,
        re.I,
    )
    captured_table = _capture_fcf_table(soup, capture, url, filed, day, currency, end)
    if fcf and len(starts) == 1 and not captured_table:
        scale = 1e9 if fcf[3].lower() == "billion" else 1e6
        capture.setdefault("reported_fcf", []).append(
            {
                "value": float(fcf[2].replace(",", "")) * scale,
                "unit": currency,
                "start": starts.pop(),
                "end": end.isoformat(),
                "filed_on": filed,
                "source": "SEC EDGAR",
                "source_url": url,
                "tag": "release:adjusted_free_cash_flow",
                "basis": "adjusted_non_gaap",
                "precision": "rounded_source_summary",
            }
        )
    for table in soup.find_all("table"):
        table_text = " ".join(table.stripped_strings)
        if not (
            re.search(r"\bin millions\b", table_text, re.I)
            and re.search(rf"FQ4\s*[- ]\s*(?:{year}|{year % 100:02d})\b", table_text, re.I)
            and re.search(r"\bGAAP\b", table_text)
        ):
            continue
        headers = re.findall(r"\bFQ([1-4])\s*[- ]\s*(\d{2,4})\b", table_text, re.I)
        expected = [
            ("4", f"{year % 100:02d}"),
            ("3", f"{year % 100:02d}"),
            ("4", f"{(year - 1) % 100:02d}"),
        ]
        if [(q, y[-2:]) for q, y in headers[:3]] != expected:
            continue
        if re.search(r"non[- ]GAAP", table_text, re.I) and table_text.lower().find(
            "non-gaap"
        ) < table_text.lower().find("gaap"):
            continue
        rows = {}
        for row in table.find_all("tr"):
            cells = [
                " ".join(cell.stripped_strings)
                for cell in row.find_all(["td", "th"], recursive=False)
            ]
            cells = [cell for cell in cells if cell]
            if not cells or cells[0].strip().casefold() not in {
                "revenue",
                "gross margin",
                "operating income",
            }:
                continue
            values = [
                float(cell.replace(",", ""))
                for cell in cells[1:]
                if re.fullmatch(r"\d[\d,]*(?:\.\d+)?", cell)
            ]
            if len(values) in (3, 6):
                rows[cells[0].strip().casefold()] = values
        if not all(key in rows for key in ("revenue", "gross margin", "operating income")):
            continue
        revenue, gross, operating = (
            rows[key][0] * 1e6 for key in ("revenue", "gross margin", "operating income")
        )
        old = rows["revenue"][2] * 1e6
        if revenue <= 0 or old <= 0:
            continue
        if capture.get("release_quarter", {}).get("period_end", "") >= end.isoformat():
            return
        capture["release_quarter"] = {
            "period_type": "standalone_quarter",
            "period_end": end.isoformat(),
            "fiscal_period": f"FY{year}-Q4",
            "source": "SEC EDGAR",
            "source_url": url,
            "filed_on": filed,
            "currency": currency,
            "basis": "gaap",
            "revenue": {
                "value": revenue,
                "unit": currency,
                "end": end.isoformat(),
                "filed_on": filed,
                "source": "SEC EDGAR",
                "source_url": url,
            },
            "revenue_growth_yoy_pct": (revenue / old - 1) * 100,
            "gross_margin_pct": gross / revenue * 100,
            "operating_margin_pct": operating / revenue * 100,
        }
        return
