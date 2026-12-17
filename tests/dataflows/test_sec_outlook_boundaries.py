from types import SimpleNamespace

import pytest

from finbotagents.dataflows.errors import VendorUnavailableError
from finbotagents.dataflows.vendors import sec_edgar, sec_outlook


def test_filings_include_only_supported_forms_dates_items_and_accessions():
    payload = {
        "form": ["8-K", "8-K/A", "10-K", "8-K", "8-K", "8-K"],
        "filingDate": [
            "2026-01-01",
            "2026-01-02",
            "2026-01-01",
            "2026-02-01",
            "2026-01-01",
            "2026-01-01",
        ],
        "accessionNumber": ["0000001234-26-000001"] * 4 + ["bad", "0000001234-26-000002"],
        "items": ["2.02", "7.01", "2.02", "2.02", "2.02", "1.01"],
    }
    rows = list(sec_outlook._filings(payload, "2026-01-31"))
    assert len(rows) == 2
    assert rows[0][2] == {"2.02"} and rows[1][2] == {"7.01"}


def test_exhibit_urls_remain_in_expected_sec_archive(monkeypatch):
    html = """<table>
    <tr><td>1</td><td>release</td><td><a href="valid.htm">release</a></td><td>EX-99.1</td></tr>
    <tr><td>2</td><td>external</td><td><a href="https://attacker.invalid/evil.htm">x</a></td><td>EX-99.1</td></tr>
    <tr><td>3</td><td>outside</td><td><a href="../other.htm">x</a></td><td>EX-99.1</td></tr>
    <tr><td>4</td><td>script</td><td><a href="report.js">x</a></td><td>EX-99.1</td></tr>
    <tr><td>5</td><td>wrong</td><td><a href="report.htm">x</a></td><td>EX-10</td></tr>
    <tr><td>6</td><td>no link</td><td>missing</td><td>EX-99</td></tr>
    <tr><td>7</td></tr></table>"""
    monkeypatch.setattr(sec_edgar, "_request", lambda url: SimpleNamespace(text=html))
    urls = list(sec_outlook._exhibits("0000001234", "0000001234-26-000001"))
    assert urls == ["https://www.sec.gov/Archives/edgar/data/1234/000000123426000001/valid.htm"]


@pytest.mark.parametrize(
    ("text", "metric", "expected"),
    [
        (
            "Revenue is expected to be $10 billion plus or minus 10%",
            "revenue",
            {"low": 9e9, "high": 11e9},
        ),
        ("Sales between $12 million and $15 million", "revenue", {"low": 12e6, "high": 15e6}),
        ("Diluted EPS expected to be $2.50 to $3.00", "eps", {"low": 2.5, "high": 3.0}),
        ("Revenue expected to be $10", "revenue", None),
        ("EPS expected to be $10 million", "eps", None),
        ("Revenue between $15 million and $12 million", "revenue", None),
        ("Revenue grew by $100 billion last quarter", "revenue", None),
    ],
)
def test_guidance_requires_unambiguous_forward_looking_values(text, metric, expected):
    assert sec_outlook._bounds(text, metric) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("First quarter fiscal 2027", (2027, 1)),
        ("Q4 FY2026", (2026, 4)),
        ("fiscal year 2028", (2028, None)),
        ("second quarter", None),
    ],
)
def test_fiscal_period_requires_a_year(text, expected):
    assert sec_outlook._period(text) == expected


@pytest.mark.parametrize("statement", ["We withdraw our guidance.", "We withdrew our guidance."])
def test_guidance_withdrawal_does_not_reuse_older_estimates(monkeypatch, statement):
    monkeypatch.setattr(sec_edgar, "cik_for", lambda _: "0000001234")
    monkeypatch.setattr(
        sec_outlook, "_releases", lambda *args: [("2026-01-01", "accession", {"2.02"})]
    )
    monkeypatch.setattr(sec_outlook, "_exhibits", lambda *args: ["https://example.invalid/release"])
    monkeypatch.setattr(
        sec_edgar, "_request", lambda _: SimpleNamespace(text=f"<p>{statement}</p>")
    )
    result = sec_outlook.get_company_guidance("ABC", "2026-01-02")
    assert result["guidance"] == []
    assert "withdrew" in result["guidance_unavailable"]


def test_missing_sec_filer_is_reported(monkeypatch):
    monkeypatch.setattr(sec_edgar, "cik_for", lambda _: None)
    assert "No SEC filer" in sec_outlook.get_company_guidance("ABC", "2026-01-02")["unavailable"]


@pytest.mark.parametrize("currency", ["USD", "CAD", None])
def test_dollar_sign_assumes_usd_without_currency_lookup(monkeypatch, currency):
    monkeypatch.setattr(sec_edgar, "cik_for", lambda _: "0000001234")
    monkeypatch.setattr(sec_outlook, "_releases", lambda *args: [("2026-01-01", "a", {"2.02"})])
    monkeypatch.setattr(sec_outlook, "_exhibits", lambda *args: ["https://example.invalid/release"])
    html = "<h2>Outlook</h2><p>FY 2027</p><p>Revenue expected to be $10 million</p>"
    monkeypatch.setattr(sec_edgar, "_request", lambda _: SimpleNamespace(text=html))

    def reporting_currency(*args):
        if currency is None:
            raise VendorUnavailableError("unavailable")
        return currency

    monkeypatch.setattr(sec_outlook, "_reporting_currency", reporting_currency)
    result = sec_outlook.get_company_guidance("ABC", "2026-01-02")
    assert result["guidance"][0]["currency"] == "USD"
    assert result["guidance"][0]["currency_source"] == "assumed_usd_from_dollar_sign"
    assert "uses_dollar_sign" not in result["guidance"][0]


@pytest.mark.parametrize("currency", ["USD", "CAD", None])
def test_no_dollar_sign_uses_same_filing_currency_if_available(monkeypatch, currency):
    monkeypatch.setattr(sec_edgar, "cik_for", lambda _: "0000001234")
    monkeypatch.setattr(sec_outlook, "_releases", lambda *args: [("2026-01-01", "a", {"2.02"})])
    monkeypatch.setattr(sec_outlook, "_exhibits", lambda *args: ["https://example.invalid/release"])
    html = "<h2>Outlook</h2><p>FY 2027</p><p>Revenue expected to be 10 million</p>"
    monkeypatch.setattr(sec_edgar, "_request", lambda _: SimpleNamespace(text=html))
    monkeypatch.setattr(sec_outlook, "_reporting_currency", lambda *args: currency)
    row = sec_outlook.get_company_guidance("ABC", "2026-01-02")["guidance"][0]
    assert row["currency"] == currency
    if currency:
        assert row["currency_source"] == "same_filing_reporting_currency"


@pytest.mark.parametrize(
    ("context", "period", "document", "expected"),
    [
        ("Quarter ends on January 31, 2027", (2027, 1), "", ["2027-01-31"]),
        ("FY 2027", (2027, None), "first quarter ended January 31, 2027", []),
        ("FY 2027 Q2", (2027, 2), "no prior period", []),
        (
            "FY 2027 Q2",
            (2027, 2),
            "Q1 FY 2027 first quarter ended January 31, 2027",
            ["2027-04-30"],
        ),
        (
            "FY 2027 Q2",
            (2027, 2),
            "Q1 FY 2027 first quarter ended January 30, 2027",
            ["2027-05-01", "2027-05-08"],
        ),
        ("FY 2027 Q2", (2027, 2), "Q3 FY 2027 third quarter ended January 31, 2027", []),
    ],
)
def test_period_end_requires_consistent_previous_quarter(context, period, document, expected):
    assert sec_outlook._period_ends(context, period, document) == expected


@pytest.mark.parametrize(
    ("line", "basis"),
    [
        ("GAAP EPS expected to be $2.00", "gaap"),
        ("Adjusted EPS expected to be $2.00", "normalized"),
        ("EPS expected to be $2.00", None),
    ],
)
def test_eps_guidance_marks_reported_basis(line, basis):
    blocks = ["Outlook", "FY 2027", line]
    records = sec_outlook._guidance(blocks, "https://example.invalid", "2026-01-01")
    assert len(records) == 1
    assert records[0]["basis"] == basis


def test_guidance_does_not_read_past_forward_looking_disclaimer():
    blocks = [
        "Outlook",
        "FY 2027",
        "Forward-looking statements",
        "Revenue expected to be $10 billion",
    ]
    assert sec_outlook._guidance(blocks, "https://example.invalid", "2026-01-01") == []


def test_non_guidance_and_long_headings_are_ignored():
    blocks = [
        "Other information",
        "FY 2027",
        "Revenue expected to be $10 billion",
        "Outlook " + "x" * 300,
    ]
    assert sec_outlook._guidance(blocks, "https://example.invalid", "2026-01-01") == []


def test_reporting_currency_requires_same_filing(monkeypatch):
    facts = {
        "facts": {
            "us-gaap": {
                "Revenues": {
                    "units": {
                        "USD": [{"filed": "2026-12-09", "end": "2026-10-25", "form": "10-Q"}],
                        "CAD": [{"filed": "2027-02-01", "end": "2027-01-25", "form": "10-Q"}],
                    }
                }
            }
        }
    }
    monkeypatch.setattr(sec_edgar, "_cached_json", lambda *args: facts)
    assert sec_outlook._reporting_currency("0000001234", "2026-12-09") == "USD"
    assert sec_outlook._reporting_currency("0000001234", "2026-12-15") is None
    facts["facts"]["us-gaap"]["Revenues"]["units"]["CAD"].append(
        {"filed": "2026-12-09", "end": "2026-10-25", "form": "10-Q"}
    )
    assert sec_outlook._reporting_currency("0000001234", "2026-12-09") is None


def test_issuer_free_cash_flow_capture_preserves_filing_and_ignores_future():
    facts = {
        "example": {
            "FreeCashFlow": {
                "units": {
                    "USD": [
                        {
                            "start": "2025-01-01",
                            "end": "2025-12-31",
                            "filed": "2026-02-01",
                            "val": 120,
                        },
                        {
                            "start": "2025-01-01",
                            "end": "2025-12-31",
                            "filed": "2027-02-01",
                            "val": 999,
                        },
                    ]
                }
            }
        }
    }
    records = sec_edgar._capture_reported_fcf(facts, "2026-12-11")
    assert len(records) == 1
    assert records[0]["value"] == 120
    assert records[0]["filed_on"] == "2026-02-01"
    assert records[0]["tag"] == "example:FreeCashFlow"


def test_guidance_table_extracts_identical_revenue_columns_and_absolute_range():
    html = """<p>The following table presents guidance for the first quarter of 2027:</p>
    <table><tr><th>FQ1-27</th><th>GAAP Outlook</th><th>Non-GAAP Outlook</th></tr>
    <tr><td>Revenue</td><td>$61.5 billion ± $1.5 billion</td>
    <td>$61.5 billion ± $1.5 billion</td></tr></table>"""
    rows = sec_outlook._table_guidance(html, "https://example.invalid/release", "2026-09-30")
    assert len(rows) == 1
    assert rows[0]["fiscal_period"] == "FY2027-Q1"
    assert (rows[0]["low"], rows[0]["high"]) == (60e9, 63e9)
    assert rows[0]["currency"] is None
    assert (
        sec_outlook._table_guidance(
            html.replace(
                "$61.5 billion ± $1.5 billion</td></tr>", "$65 billion ± $1 billion</td></tr>"
            ),
            "url",
            "2026-09-30",
        )
        == []
    )


def test_capture_quarter_and_adjusted_fcf_from_same_release():
    html = """<p>Results for fourth quarter and full year of fiscal 2026, which ended September 3, 2026.</p>
    <p>Adjusted free cash flow was $33.20 billion for the fourth quarter and $62.31 billion for the full year of 2026.</p>
    <table><tr><td>Quarterly Financial Results (in millions) GAAP Non-GAAP</td></tr>
    <tr><td>FQ4-26</td><td>FQ3-26</td><td>FQ4-25</td></tr>
    <tr><td>Revenue</td><td>54,229</td><td>41,456</td><td>11,315</td></tr>
    <tr><td>Gross margin</td><td>47,047</td><td>35,056</td><td>5,054</td></tr>
    <tr><td>Operating income</td><td>43,751</td><td>33,318</td><td>3,654</td></tr></table>"""
    captured = {
        "income_statement": [
            {
                "metric": "Revenue",
                "unit": "USD",
                "start": "2025-08-29",
                "end": "2026-09-03",
                "filed_on": "2026-10-09",
            }
        ]
    }
    token = sec_edgar.statement_capture.set(captured)
    try:
        sec_outlook._capture_quarterly_release(
            html, "https://example.invalid/release", "2026-09-30", "2026-12-14"
        )
    finally:
        sec_edgar.statement_capture.reset(token)
    assert captured["release_quarter"]["revenue"]["value"] == 54229000000
    assert captured["release_quarter"]["period_end"] == "2026-09-03"
    assert captured["reported_fcf"][0]["value"] == 62310000000
    assert captured["reported_fcf"][0]["basis"] == "adjusted_non_gaap"
    assert captured["reported_fcf"][0]["filed_on"] == "2026-09-30"


def test_fcf_table_captures_precise_values_for_both_verified_years():
    from bs4 import BeautifulSoup

    html = """<p>Reconciliation of non-GAAP measures (in millions)</p><table>
    <tr><th>4th Qtr.</th><th>3rd Qtr.</th><th>4th Qtr.</th><th>Year Ended</th><th>Year Ended</th></tr>
    <tr><td>September 3, 2026</td><td>May 28, 2026</td><td>August 28, 2025</td>
    <td>September 3, 2026</td><td>August 28, 2025</td></tr>
    <tr><td>Adjusted free cash flow</td><td>33,199</td><td>18,304</td><td>803</td><td>62,308</td><td>3,721</td></tr></table>"""
    from datetime import date

    capture = {
        "income_statement": [
            {
                "metric": "Revenue",
                "unit": "USD",
                "start": "2025-08-29",
                "end": "2026-09-03",
                "filed_on": "2026-10-09",
            },
            {
                "metric": "Revenue",
                "unit": "USD",
                "start": "2024-08-30",
                "end": "2025-08-28",
                "filed_on": "2026-10-09",
            },
        ]
    }
    assert sec_outlook._capture_fcf_table(
        BeautifulSoup(html, "html.parser"),
        capture,
        "https://example.invalid",
        "2026-09-30",
        "2026-12-14",
        "USD",
        date(2026, 9, 3),
    )
    assert [r["value"] for r in capture["reported_fcf"]] == [62308000000, 3721000000]
    assert (
        capture["reported_fcf"][0]["verified_definition"]
        == capture["reported_fcf"][1]["verified_definition"]
    )
    restricted = {"income_statement": capture["income_statement"]}
    assert not sec_outlook._capture_fcf_table(
        BeautifulSoup(html, "html.parser"),
        restricted,
        "url",
        "2026-09-30",
        "2026-09-30",
        "USD",
        date(2026, 9, 3),
    )
    assert "reported_fcf" not in restricted


def test_quarter_year_guidance_heading_ignores_prior_year_comparison():
    blocks = ["Financial Guidance", "Fourth Quarter 2026 Guidance",
              "•Net sales are expected to be between $240.0 billion and $247.0 billion, compared with fourth quarter 2025."]
    row, = sec_outlook._guidance(blocks, "release", "2026-10-29")
    assert (row["fiscal_period"], row["low"], row["high"]) == ("FY2026-Q4", 240e9, 247e9)
    assert sec_outlook._period("Growth compared with fourth quarter 2025") is None


def test_fiscal_outlook_distinguishes_year_quarter_adjustments_and_bookings():
    def table(period, revenue, eps):
        return f"""<table><tr><td colspan="6">{period}</td></tr>
        <tr><td>$ in millions except for per share amounts</td><td></td><td>Outlook (b)</td><td>Adjustments</td></tr>
        <tr><td>GAAP</td></tr>
        <tr><td>Total net revenue</td><td></td><td>{revenue}</td><td>$80</td></tr>
        <tr><td>Diluted net income per share</td><td></td><td>{eps}</td></tr>
        <tr><td>Non-GAAP</td></tr><tr><td>Net Bookings</td><td>$10 to $20</td></tr></table>"""
    year = table("Fiscal Year Ending March 31, 2027", "$7,980 to $8,180", "$0.57 to $0.75")
    quarter = table("Three Months Ending December 31, 2026", "$3,270 to $3,420", "$1.30 to $1.44")
    rows = sec_outlook._table_guidance(year + quarter, "release", "2026-11-09")
    assert [(r["fiscal_period"], r["metric"], r["low"], r["high"]) for r in rows] == [
        ("FY2027", "revenue", 7980e6, 8180e6), ("FY2027", "eps", .57, .75),
        ("FY2027-Q3", "revenue", 3270e6, 3420e6), ("FY2027-Q3", "eps", 1.30, 1.44)]
    assert rows[-1]["period_ends"] == ["2026-12-31"]
    assert rows[-1]["basis"] == "gaap"
    shifted = year.replace("$7,980 to $8,180", "").replace("$80", "$8 to $9")
    assert [r["metric"] for r in sec_outlook._table_guidance(shifted, "release", "2026-11-09")] == ["eps"]
    assert sec_outlook._table_guidance(quarter, "release", "2026-11-09") == []
    assert sec_outlook._table_guidance(year.replace("Outlook", "Actual"), "release", "2026-11-09") == []
