from datetime import date

import pytest
from bs4 import BeautifulSoup

from finbotagents.dataflows.vendors import sec_edgar as sec, sec_tables as tables

DAY = "2026-01-05"


def row(*cells):
    return "<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>"


def outlook(period="Fiscal Year Ending December 31, 2026", value="$1 to $3", heading="Outlook"):
    return (
        "<table>"
        + row(period)
        + row("$ in millions except for per share amounts", heading)
        + row("GAAP")
        + row("Total net revenue", value)
        + "</table>"
    )


@pytest.mark.parametrize(
    "html",
    [
        outlook(period="Unspecified"),
        outlook(period="Fiscal Year Ending December 31, 2025"),
        outlook(value="$4 to $1"),
        outlook(value="undisclosed"),
        outlook(heading="Outlook adjustment"),
        outlook(period="Three Months Ending March 31, 2026"),
        "<table><tr></tr>" + row(outlook(value="unknown")) + "</table>",
    ],
)
def test_unusable_ranges_are_not_forecasts(html):
    assert tables._table_guidance(html, "url", DAY) == []


def test_quarter_alignment_requires_matching_fiscal_month():
    html = (
        outlook()
        + outlook("Three Months Ending May 31, 2026")
        + outlook("Three Months Ending June 30, 2026")
    )
    result = tables._table_guidance(html, "url", DAY)
    assert [(r["fiscal_period"], r["high"]) for r in result] == [
        ("FY2026", 3e6),
        ("FY2026-Q2", 3e6),
    ]


@pytest.mark.parametrize(
    "header,metric,values",
    [
        ("FQ2-26", "Revenue", ["10 ± 2"]),
        ("FQ2-26", "Revenue", ["1 million ± 2 million"]),
        ("FQ2-26", "Revenue", ["1 million ± 0.1", "2 million ± 0.1"]),
        ("FQ2-26", "Diluted EPS", ["1 ± 0.1", "2 ± 0.1"]),
        ("FQ2-26 GAAP", "Diluted EPS", ["1 ± 0.1", "2 ± 0.1"]),
        ("FQ2-26 Non-GAAP GAAP", "Diluted EPS", ["1 ± 0.1", "2 ± 0.1"]),
        ("FQ2-26", "Diluted EPS", ["1 million ± 0.1"]),
        ("Fiscal year", "Revenue", ["10 billion ± 2"]),
    ],
)
def test_ambiguous_guidance(header, metric, values):
    html = "Guidance<table>" + row(header) + row("") + row(metric, "n/a", *values) + "</table>"
    assert tables._table_guidance(html, "url", DAY) == []


def test_basis_and_currency_scales():
    html = (
        "Guidance<table>"
        + row("FQ1-2026 GAAP Non-GAAP")
        + row("Diluted EPS", "$2 ± $1", "$4 ± $1")
        + row("Revenue", "$2 billion +/- $100 million")
        + "</table>"
    )
    records = tables._table_guidance(html, "url", DAY)
    assert [(x["basis"], x["low"]) for x in records] == [
        ("gaap", 1),
        ("normalized", 3),
        (None, 1.9e9),
    ]


HEADER = "4th qtr 3rd qtr 4th qtr year ended"
DATES = "December 31, 2025 September 30, 2025 December 31, 2024 December 31, 2025 December 31, 2024"


@pytest.mark.parametrize(
    "header,dates,values",
    [
        ("", DATES, [1]),
        ("Year ended", DATES, [1]),
        (HEADER, DATES, [1]),
        ("in millions " + HEADER, "", [1]),
        ("in millions " + HEADER, DATES, ["n/a", 1, 2, 3, 4]),
    ],
)
def test_incomplete_fcf_columns(header, dates, values):
    soup = BeautifulSoup(
        "<table>" + row(header, dates) + row("Adjusted free cash flow", *values) + "</table>",
        "html.parser",
    )
    assert not tables._capture_fcf_table(soup, {}, "url", DAY, DAY, "USD", date(2025, 12, 31))


PREFIX = "Fourth quarter and full year of fiscal 2025 ended December 31, 2025 "
METRICS = row("Revenue", 10, 9, 8) + row("Gross margin", 4, 3, 2) + row("Operating income", 3, 2, 1)
COLUMNS = "In millions GAAP FQ4-25 FQ3-25 FQ4-24"
REVENUE = {
    "metric": "Revenue",
    "end": "2025-12-31",
    "start": "2025-01-01",
    "unit": "USD",
    "filed_on": DAY,
}


@pytest.mark.parametrize(
    "html",
    [
        "invalid",
        PREFIX + "<table>Other</table>",
        PREFIX + "<table>" + row(COLUMNS.replace("FQ3", "FQ2")) + METRICS + "</table>",
        PREFIX + "<table>" + row("Non-GAAP " + COLUMNS) + METRICS + "</table>",
        PREFIX + "<table>" + row(COLUMNS) + row("Revenue", 10, 9) + "</table>",
        PREFIX + "<table>" + row(COLUMNS) + METRICS.replace(">10<", ">0<") + "</table>",
    ],
)
def test_invalid_quarter_never_overwrites_existing_data(html):
    context = {"income_statement": [REVENUE]}
    token = sec.statement_capture.set(context)
    try:
        tables._capture_quarterly_release(html, "url", DAY, DAY)
        assert "release_quarter" not in context
    finally:
        sec.statement_capture.reset(token)


def test_quarter_capture_requires_currency_and_preserves_first_release():
    context = {}
    token = sec.statement_capture.set(context)
    html = (
        PREFIX
        + "Adjusted free cash flow $3 million for the full year of 2025 <table>"
        + row(COLUMNS)
        + METRICS
        + "</table>"
    )
    try:
        tables._capture_quarterly_release(html, "unknown", DAY, DAY)
        assert not context
        context["income_statement"] = [REVENUE]
        tables._capture_quarterly_release(html, "first", DAY, DAY)
        assert context["reported_fcf"][0]["value"] == 3e6
        tables._capture_quarterly_release(html, "second", DAY, DAY)
        assert context["release_quarter"]["source_url"] == "first"
        assert context["release_quarter"]["gross_margin_pct"] == 40
    finally:
        sec.statement_capture.reset(token)


@pytest.mark.parametrize("kind", ["income_statement", "cashflow"])
def test_statement_capture_excludes_future_revisions(monkeypatch, kind):
    tag = sec._STATEMENTS[kind][0][1][0]
    fact = {
        "start": "2024-01-01",
        "end": "2024-12-31",
        "filed": "2025-02-01",
        "form": "10-K",
        "val": 1000000,
    }
    units = {
        "units": {"USD": [fact, fact | {"filed": "2025-01-31"}, fact | {"filed": "2027-01-01"}]}
    }
    facts = {"us-gaap": {tag: units}, "custom": {"Other": {}, "FreeCashFlow": units}, "bad": None}
    monkeypatch.setattr(sec, "cik_for", lambda _: "123")
    monkeypatch.setattr(sec, "_cached_json", lambda *_: {"facts": facts})
    capture = {}
    token = sec.statement_capture.set(capture)
    try:
        with pytest.raises(sec.NoMarketDataError):
            sec._statement(kind, "TEST", "annual", "2024-12-31", "Test")
        sec._statement(kind, "TEST", "annual", DAY, "Test")
        assert {r["filed_on"] for r in capture[kind]} == {"2025-01-31", "2025-02-01"}
        if kind == "cashflow":
            assert len(capture["reported_fcf"]) == 2
    finally:
        sec.statement_capture.reset(token)
