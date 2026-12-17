from types import SimpleNamespace

import pytest

from finbotagents.dataflows.vendors import sec_edgar, sec_outlook

pytestmark = pytest.mark.unit


def test_sec_guidance_reads_dated_exhibits_and_matches_verified_estimate_period(monkeypatch):
    accession = "0001045810-26-000073"
    schedule = "0001045810-26-000080"
    future = "0001045810-26-000090"
    payload = {"filings": {"recent": {
        "form": ["8-K"] * 3, "filingDate": ["2026-11-19", "2026-09-03", "2026-08-26"],
        "accessionNumber": [future, schedule, accession], "items": ["2.02", "7.01", "2.02"],
    }}}
    release = """
        <h1>Financial Results for Second Quarter Fiscal 2027</h1>
        <p>Revenue was reported for the second quarter ended July 26, 2026.</p>
        <div><b>Outlook</b></div>
        <div>Outlook for the third quarter of fiscal 2027 is as follows:</div>
        <div>Revenue is expected to be <span>$</span><span>108.0 billion</span>, plus or minus 2%.</div>
    """
    urls = []

    def request(url):
        urls.append(url)
        assert future.replace("-", "") not in url
        if url.endswith("-index.htm"):
            return SimpleNamespace(text="""<table><tr>
                <td>2</td><td>Press Release</td><td><a href="exhibit.htm">exhibit.htm</a></td><td>EX-99.1</td>
                </tr></table>""")
        if schedule.replace("-", "") in url:
            return SimpleNamespace(text="<p>Company to announce financial results on November 18, 2026</p>")
        return SimpleNamespace(text=release)

    def cached(_url, name):
        if name.startswith("submissions_"):
            return payload
        return {"facts": {"us-gaap": {"Revenues": {"units": {"USD": [{"filed": "2026-08-26"}]}}}}}

    monkeypatch.setattr(sec_edgar, "cik_for", lambda _: "0001045810")
    monkeypatch.setattr(sec_edgar, "_cached_json", cached)
    monkeypatch.setattr(sec_edgar, "_request", request)
    company = sec_outlook.get_company_guidance("NVDA", "2026-09-15")

    assert len(urls) == 4
    guidance, = company["guidance"]
    assert guidance["period_ends"] == ["2026-10-25", "2026-11-01"]
    assert guidance["fiscal_period"] == "FY2027-Q3"
    assert (guidance["currency"], guidance["low"], guidance["high"]) == ("USD", 105840000000, 110160000000)


def test_price_targets_retry_uses_fresh_ticker_and_shared_profile(monkeypatch):
    import requests

    from finbotagents.dataflows.fundamentals_runtime import runtime
    from finbotagents.dataflows.vendors.yahoo import outlook
    from finbotagents.dataflows.vendors.yahoo.fundamentals import profile_capture

    instances = []
    class Ticker:
        def __init__(self, symbol):
            instances.append(self)
        def get_analyst_price_targets(self):
            if len(instances) == 1:
                raise requests.Timeout()
            return {"current": 10, "median": 12}
        def get_info(self):
            raise AssertionError("shared profile must avoid a second request")
    monkeypatch.setattr(outlook.yf, "Ticker", Ticker)
    monkeypatch.setattr(outlook, "get_current_date", lambda: "2026-01-01")
    monkeypatch.setattr("finbotagents.dataflows.vendors.yahoo.common.time.sleep", lambda _: None)
    profile_token = profile_capture.set({})
    runtime_token = runtime.set({"timeouts": 0, "retries": 0})
    try:
        result = outlook.get_analyst_price_targets("MU", "2026-01-01")
    finally:
        runtime.reset(runtime_token)
        profile_capture.reset(profile_token)
    assert result["median"] == 12
    assert len(instances) == 2
