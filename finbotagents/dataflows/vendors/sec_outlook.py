"""Read date-filtered earnings releases and their explicitly stated outlook."""

import calendar
import re
from contextlib import suppress
from datetime import date, datetime, timedelta
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from finbotagents.dataflows.date_window import get_current_date
from finbotagents.dataflows.errors import VendorUnavailableError
from finbotagents.dataflows.vendors import sec_edgar

_SUBMISSIONS = "https://data.sec.gov/submissions/"
_ARCHIVES = "https://www.sec.gov/Archives/edgar/data/"
_DATE = (
    r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
    r"\s+\d{1,2},?\s+\d{4}"
)
_QUARTERS = {"first": 1, "second": 2, "third": 3, "fourth": 4}
_QUARTER = r"(?:(first|second|third|fourth)[ -]quarter|Q([1-4])\b)"
_YEAR = r"(?:fiscal(?: year)?\s+|FY\s*)(20\d{2})"
_NUMBER = r"\d[\d,]*(?:\.\d+)?"
_AMOUNT = rf"(?:(?:US\$|USD|\$)\s*)?({_NUMBER})(?:\s+(billion|million))?"
_BLOCK_TAGS = ("p", "div", "li", "h1", "h2", "h3", "h4")


def _parse_date(text):
    try:
        return datetime.strptime(text.replace(",", ""), "%B %d %Y").date()
    except ValueError:
        return None


def _filings(payload, as_of_date):
    keys = ("form", "filingDate", "accessionNumber", "items")
    for form, filed, accession, items in zip(*(payload.get(key, []) for key in keys), strict=False):
        if (
            filed <= as_of_date
            and form in {"8-K", "8-K/A"}
            and re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession)
        ):
            relevant = set(re.findall(r"\d\.\d{2}", items))
            if relevant & {"2.02", "7.01"}:
                yield filed, accession, relevant


def _releases(cik, as_of_date):
    data = sec_edgar._cached_json(f"{_SUBMISSIONS}CIK{cik}.json", f"submissions_{cik}.json")
    earliest = (date.fromisoformat(as_of_date) - timedelta(days=180)).isoformat()
    filings = list(_filings(data.get("filings", {}).get("recent", {}), as_of_date))
    for archive in data.get("filings", {}).get("files", []):
        name = archive.get("name", "")
        if (
            archive.get("filingFrom", "") <= as_of_date
            and archive.get("filingTo", "") >= earliest
            and re.fullmatch(rf"CIK{cik}-submissions-\d+\.json", name)
        ):
            filings.extend(_filings(sec_edgar._cached_json(_SUBMISSIONS + name, name), as_of_date))
    return sorted(
        (row for row in filings if row[0] >= earliest), key=lambda row: row[:2], reverse=True
    )


def _exhibits(cik, accession):
    base = f"{_ARCHIVES}{int(cik)}/{accession.replace('-', '')}/"
    index = BeautifulSoup(sec_edgar._request(f"{base}{accession}-index.htm").text, "html.parser")
    for row in index.find_all("tr"):
        cells = row.find_all("td")
        if len(cells) < 4 or not re.fullmatch(r"EX-99(?:\.\d+)?", cells[3].get_text(strip=True)):
            continue
        link = cells[2].find("a", href=True)
        if not link:
            continue
        url = urljoin(base, link["href"])
        if url.startswith(base) and re.fullmatch(
            r"[\w.-]+\.html?", urlsplit(url).path.rsplit("/", 1)[-1]
        ):
            yield url


def _blocks(html):
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(["script", "style", "ix:header"]):
        tag.decompose()
    return [
        " ".join(tag.get_text(" ", strip=True).split())
        for tag in soup.find_all(_BLOCK_TAGS)
        if not tag.find(_BLOCK_TAGS)
    ]


def _period(text):
    quarter = re.search(_QUARTER, text, re.I)
    year = re.search(_YEAR, text, re.I)
    if not year:
        return None
    number = None
    if quarter:
        number = _QUARTERS[quarter[1].lower()] if quarter[1] else int(quarter[2])
    return int(year[1]), number


def _period_ends(context, period, document):
    ending = re.search(rf"\bend(?:s|ing)?\s+(?:on\s+)?({_DATE})", context, re.I)
    if ending and (day := _parse_date(ending[1])):
        return [day.isoformat()]

    # Some releases identify the next quarter only by number. Anchor it to
    # the immediately preceding reported quarter in the same release.
    reported = re.search(rf"{_QUARTER}\s+(?:period\s+)?ended\s+({_DATE})", document, re.I)
    if not reported or not period[1]:
        return []
    previous = _QUARTERS[reported[1].lower()] if reported[1] else int(reported[2])
    reported_end = _parse_date(reported[3])
    prior_context = _period(document.partition(reported[0])[0][:650])
    expected_prior = (period[0] - 1, 4) if period[1] == 1 else (period[0], period[1] - 1)
    if not reported_end or previous != expected_prior[1] or prior_context != expected_prior:
        return []
    if reported_end.day == calendar.monthrange(reported_end.year, reported_end.month)[1]:
        year, month = divmod(reported_end.year * 12 + reported_end.month + 2, 12)
        return [date(year, month + 1, calendar.monthrange(year, month + 1)[1]).isoformat()]
    return [(reported_end + timedelta(weeks=weeks)).isoformat() for weeks in (13, 14)]


def _bounds(text, metric):
    # Require a forward-looking statement and anchor the number to the named metric.
    name = (
        r"(?:net |total )?(?:revenue|sales)"
        if metric == "revenue"
        else (r"(?:(?:diluted )?earnings per (?:diluted )?share|(?:diluted )?EPS)")
    )
    match = re.search(
        rf"\b{name}\b(?:\s*\((?:GAAP|non-GAAP|adjusted)\))?\s+(?:(?:is|are)\s+)?"
        rf"(?:(?:expected|projected|forecast)\s+(?:to be|to range from|at|in)|(?:of|between|from))\s+"
        rf"(?:in (?:the )?range of\s+|between\s+|approximately\s+|about\s+)?{_AMOUNT}"
        rf"(?:\s*(?:to|and|–|—|-)\s*{_AMOUNT})?"
        rf"(?:\s*,?\s*(?:plus or minus|\+/-|±)\s*({_NUMBER})\s*%)?",
        text,
        re.I,
    )
    if not match:
        return None
    first, first_unit, second, second_unit, percent = match.groups()
    scale = {None: 1, "million": 1_000_000, "billion": 1_000_000_000}
    unit = (first_unit or second_unit or "").lower() or None
    if (metric == "revenue") != bool(unit):
        return None
    low = float(first.replace(",", "")) * scale[(first_unit or unit or "").lower() or None]
    high = (
        float(second.replace(",", "")) * scale[(second_unit or unit or "").lower() or None]
        if second
        else low
    )
    if percent:
        margin = low * float(percent.replace(",", "")) / 100
        low, high = low - margin, high + margin
    if low > high:
        return None
    return {"low": round(low, 6), "high": round(high, 6)}


def _guidance(blocks, url, filed):
    document = " ".join(blocks)
    for index, block in enumerate(blocks):
        if not re.match(
            r"^(?:(?:FY\s*20\d{2}|20\d{2}|\w+ quarter)\s+)?"
            r"(?:financial )?(?:outlook|guidance)\b",
            block,
            re.I,
        ):
            continue
        if len(block) > 220:
            continue
        records = []
        context = block
        period = _period(context)
        for line in blocks[index : index + 12]:
            if line != block and re.match(
                r"^(?:about |forward-looking|non-gaap measures|for further)", line, re.I
            ):
                break
            if new_period := _period(line):
                period, context = new_period, line
            if not period:
                continue
            for metric in ("revenue", "eps"):
                bounds = _bounds(line, metric)
                if not bounds:
                    continue
                basis = None
                if metric == "eps":
                    if re.search(r"non[ -]GAAP|adjusted", line, re.I):
                        basis = "normalized"
                    elif re.search(r"\bGAAP\b", line, re.I):
                        basis = "gaap"
                # Dollar signs alone are ambiguous for issuers reporting in
                # CAD/AUD and other dollars. Resolve the unit in the caller.
                currency = "USD" if re.search(r"\bUSD\b|US\$|U\.S\. dollars", line, re.I) else None
                year, quarter = period
                records.append(
                    {
                        "metric": metric,
                        "basis": basis,
                        "currency": currency,
                        "uses_dollar_sign": "$" in line,
                        "fiscal_period": f"FY{year}-Q{quarter}" if quarter else f"FY{year}",
                        "period_ends": _period_ends(context, period, document),
                        "period_type": "quarter" if quarter else "year",
                        "filed_on": filed,
                        "source_url": url,
                        **bounds,
                    }
                )
        if records:
            return records
    return []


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


def _reporting_currency(cik, filed):
    data = sec_edgar._cached_json(sec_edgar._FACTS_URL.format(cik=cik), f"CIK{cik}.json")
    facts = data.get("facts", {}).get("us-gaap", {})
    currencies = set()
    for tag in sec_edgar._STATEMENTS["income_statement"][0][1]:
        for unit, values in facts.get(tag, {}).get("units", {}).items():
            if any(value.get("filed") == filed for value in values):
                currencies.add(unit)
    return currencies.pop() if len(currencies) == 1 else None


def get_company_guidance(ticker, as_of_date=None):
    day = as_of_date or get_current_date()
    cik = sec_edgar.cik_for(ticker)
    if not cik:
        return {"source": "SEC EDGAR", "unavailable": "No SEC filer found for this symbol."}
    result = {"source": "SEC EDGAR", "guidance": []}
    releases = _releases(cik, day)
    last_results = next((row for row in releases if "2.02" in row[2]), None)
    updates = [row for row in releases if last_results is None or row[:2] > last_results[:2]]
    selected = updates[:7] + ([last_results] if last_results else [])
    withdrawn = False
    guidance_seen = False
    for filed, accession, _ in selected:
        for url in _exhibits(cik, accession):
            html = sec_edgar._request(url).text
            blocks = _blocks(html)
            guidance_seen = guidance_seen or any(
                re.search(r"\b(?:outlook|guidance)\b", block, re.I) for block in blocks
            )
            _capture_quarterly_release(html, url, filed, day)
            if not result["guidance"] and not withdrawn:
                result["guidance"] = _guidance(blocks, url, filed) or _table_guidance(
                    html, url, filed
                )
                if not result["guidance"] and any(
                    re.search(
                        r"\b(?:withdraw(?:s|ing|n)?|withdrew)\s+(?:(?:its|our|previously issued|previous)\s+){0,3}"
                        r"(?:financial\s+)?(?:outlook|guidance)\b",
                        block,
                        re.I,
                    )
                    for block in blocks
                ):
                    withdrawn = True
                    result["guidance_status"] = "withdrawn"
                    result["withdrawal_filed_on"] = filed
                    result["guidance_unavailable"] = (
                        f"Company withdrew guidance in its {filed} release."
                    )
                    result["withdrawal_source_url"] = url
    records = result["guidance"]
    filing_currency = None
    if any(not row["uses_dollar_sign"] and row["currency"] is None for row in records):
        with suppress(VendorUnavailableError):
            filing_currency = _reporting_currency(cik, records[0]["filed_on"])
    for row in records:
        if row["uses_dollar_sign"] and row["currency"] is None:
            row["currency"] = "USD"
            row["currency_source"] = "assumed_usd_from_dollar_sign"
        elif row["currency"] is None and filing_currency:
            row["currency"] = filing_currency
            row["currency_source"] = "same_filing_reporting_currency"
        del row["uses_dollar_sign"]
    if not records and not withdrawn:
        result["guidance_unavailable"] = (
            "No supported numeric revenue or EPS outlook found in the latest releases."
        )
        result["guidance_reason"] = (
            "unsupported_or_ambiguous_guidance_format"
            if guidance_seen
            else "no_supported_guidance_found"
        )
    return result
