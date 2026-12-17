"""Yahoo's company P/E history and a sample of same-industry peers."""

from calendar import monthrange
from contextlib import suppress
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
from statistics import mean, median
from urllib.parse import quote

import yfinance as yf
from yfinance.const import _BASE_URL_
from yfinance.data import YfData

from finbotagents.dataflows.config import get_config
from finbotagents.dataflows.files import replace_file
from finbotagents.dataflows.fundamentals_runtime import runtime
from finbotagents.dataflows.errors import NoMarketDataError, VendorUnavailableError
from finbotagents.dataflows.vendors.yahoo.common import yf_retry
from finbotagents.dataflows.vendors.yahoo.outlook import _number, _observation

_MAX_PEERS = 12
_US_EXCHANGES = {"NMS", "NGM", "NCM", "NYQ", "ASE", "PCX", "BTS", "NASDAQ", "NYSE"}


def _positive(value):
    value = _number(value)
    return value if value is not None and value > 0 else None


def _is_us_listing(profile):
    return profile.get("market") == "us_market" or profile.get("exchange") in _US_EXCHANGES


def compare_pe_benchmarks(fundamentals, benchmarks):
    """Use the report's Yahoo trailing P/E as the numerator for both comparisons."""
    label = "PE Ratio (TTM): "
    current = None
    if isinstance(fundamentals, str):
        for line in fundamentals.splitlines():
            if line.startswith(label):
                with suppress(ValueError):
                    current = _positive(float(line[len(label):]))
                break

    result = dict(benchmarks)
    for section, reference, difference in (
        ("industry", "median_trailing_pe", "company_vs_peer_median_pct"),
        ("company_history", "mean_trailing_pe", "company_vs_history_mean_pct"),
    ):
        data = result.get(section)
        if not isinstance(data, dict):
            continue
        # Older cached results included a second current value and its comparison.
        result[section] = {key: value for key, value in data.items()
                           if key not in {"company_trailing_pe", difference}}
        baseline = _positive(data.get(reference))
        if current is not None and baseline is not None:
            result[section][difference] = round((current / baseline - 1) * 100, 2)
    return result


def get_industry_pe(ticker, as_of_date=None):
    def fetch(symbol, day):
        profile = yf_retry(lambda: yf.Ticker(symbol).get_info()) or {}
        industry = profile.get("industryKey")
        if not industry or not _is_us_listing(profile):
            return {}
        companies = yf_retry(lambda: yf.Industry(industry, region="US").top_companies)
        if companies is None:
            return {}
        peers = [peer for peer in companies.index.unique()
                 if isinstance(peer, str) and peer.upper() != symbol][:_MAX_PEERS]
        values = {}
        for peer in peers:
            try:
                info = yf_retry(lambda peer=peer: yf.Ticker(peer).get_info()) or {}
            except VendorUnavailableError:
                continue
            if (info.get("industryKey") == industry and _is_us_listing(info)
                    and (value := _positive(info.get("trailingPE"))) is not None):
                values[peer] = value
        if len(values) < 2:
            return {}
        return {
            "date": day, "industry": profile.get("industry") or industry, "market": "US",
            "sample": "Yahoo Finance selected peers", "peers": list(values),
            "peer_count": len(values), "candidates_checked": len(peers),
            "mean_trailing_pe": round(mean(values.values()), 2),
            "median_trailing_pe": round(median(values.values()), 2),
        }

    result = _observation(ticker, as_of_date, "industry_pe", fetch)
    if "unavailable" in result:
        raise NoMarketDataError(ticker, detail=result["unavailable"])
    return result


def _pe_window_start(end, quarters):
    if type(quarters) is not int or quarters < 2:
        raise ValueError("pe_history_quarters must be an integer of at least 2")
    year, month = divmod(end.year * 12 + end.month - 1 - 3 * quarters, 12)
    last_day = monthrange(year, month + 1)[1]
    return date(year, month + 1, min(end.day, last_day)) + timedelta(days=1)


def _quarterly_pe(symbol, start, end):
    # get_valuation_measures slices after fetching all metrics. Use its shared
    # yfinance transport and the same quarterly Trailing P/E series directly.
    url = f"{_BASE_URL_}/ws/fundamentals-timeseries/v1/finance/timeseries/{quote(symbol, safe='')}"
    epoch = date(1970, 1, 1)
    params = {
        "symbol": symbol, "type": "quarterlyPeRatio",
        "period1": (start - epoch).days * 86400,
        "period2": ((end - epoch).days + 1) * 86400,
    }
    payload = yf_retry(lambda: YfData().get_raw_json(url, params=params)) or {}
    series = payload.get("timeseries") or {}
    if series.get("error"):
        raise VendorUnavailableError("Yahoo quarterly P/E request failed")
    values = {}
    for item in series.get("result") or []:
        for point in item.get("quarterlyPeRatio") or []:
            if not isinstance(point, dict):
                continue
            try:
                period_end = date.fromisoformat(point["asOfDate"])
            except (KeyError, ValueError, TypeError):
                continue
            value = _positive((point.get("reportedValue") or {}).get("raw"))
            if start <= period_end <= end and value is not None:
                values[period_end.isoformat()] = value
    return values


def _read_pe_history(path, symbol, day, start, quarters):
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(payload["saved_at"])).total_seconds()
        values = payload["observations"]
        if (payload["symbol"] == symbol and payload["observed_on"] == day
                and 0 <= age <= 86400 and isinstance(values, dict) and 2 <= len(values) <= quarters
                and all(start <= date.fromisoformat(end) <= date.fromisoformat(day) and _positive(value)
                        for end, value in values.items())):
            return values
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        pass
    return {}


def _pe_summary(observations):
    return {
        "frequency": "quarterly", "observation_count": len(observations),
        "first_period_end": min(observations), "last_period_end": max(observations),
        "mean_trailing_pe": round(mean(observations.values()), 2),
        "median_trailing_pe": round(median(observations.values()), 2),
    }


def get_company_pe_history(ticker, as_of_date=None):
    def fetch(symbol, day):
        # _observation validates the ticker and rejects historical runs first.
        stats = runtime.get()
        config = get_config()
        quarters = config.get("pe_history_quarters", 20)
        end = date.fromisoformat(day)
        start = _pe_window_start(end, quarters)
        path = Path(config["data_cache_dir"]) / "yahoo_pe_history" / f"{symbol}-{day}-{quarters}q.json"
        cached = _read_pe_history(path, symbol, day, start, quarters)
        if stats is not None:
            key = "cache_hit" if cached else "cache_miss"
            stats[key] = stats.get(key, 0) + 1
        if cached:
            return _pe_summary(cached)
        values = _quarterly_pe(symbol, start, end)
        observations = dict(sorted(values.items())[-quarters:])
        if len(observations) < 2:
            return {}
        with suppress(OSError, ValueError, TypeError):
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps({"symbol": symbol, "observed_on": day,
                                  "saved_at": datetime.now(timezone.utc).isoformat(),
                                  "observations": observations}, allow_nan=False)
            replace_file(path, lambda tmp: Path(tmp).write_text(payload, encoding="utf-8"))
        return _pe_summary(observations)

    return _observation(ticker, as_of_date, "company_pe_history", fetch)
