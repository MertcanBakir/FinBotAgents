# Macro evidence and market display

Macro remains a single model invocation. Six FRED series and relevant global
headlines are collected before invocation. Supporting logic lives in
`agents/analyst_support/macro/evidence.py`, outside the analyst entry point.

| Series | Short horizon | Medium horizon | Long horizon |
| --- | --- | --- | --- |
| CPI and core PCE | 15 months | 18 months | 27 months |
| Effective fed funds and unemployment | 6 months | 12 months | 24 months |
| 10-year Treasury and 10y–2y spread | 3 months | 6 months | 12 months |

Windows use calendar months converted to days at the analysis date. Daily
series have a ten-day boundary buffer for weekends and delayed final observations.
These are history windows, not forecasts.

Python computes inflation MoM/YoY using exact calendar references. Rate and
spread changes use basis points; unemployment changes use percentage points.
Daily comparisons use the nearest earlier observation within seven days of the
calendar target. Missing references are reported as unavailable, never replaced
with a shorter window and mislabeled as an annual change.

The FRED vendor pins realtime start/end and reports the actual vintage date.
The public Markdown tool retains reference observations before truncating its
display table. Macro analysis uses the complete structured observation window,
calculates comparisons once and sends metadata, those comparisons and only five
recent observations to the model. Raw window-relative percentage changes are
not forwarded as inflation or rate comparisons.

Global search headlines require an explicit macroeconomic/policy topic to pass
the relevance filter. A search response without relevant headlines is marked as
no usable records, not a claim that no macro events occurred. The model is asked
for a compact table, conflicting signals, at most three supported transmission
channels and one short coverage note. Vintage metadata does not establish an
individual release timestamp or guarantee news publication availability.

Market model instructions request two decimal places for displayed prices,
indicators and percentages. Python-rendered zones and last observed prices use
two decimals as well. Calculation inputs and stored results retain their full
precision; dates, periods, counts and integer volumes are unchanged.

## Deterministic macro key findings

Normal analysis and `key-findings --analysts macro` share structured FRED
observations and calculations. The normal report still includes filtered global
headlines and one model invocation; the local command fetches no headlines and
uses no model. `--horizon all` fetches each series once at the widest window and
then applies each horizon's window independently. Findings are stored in
`macro_key_findings`; they are not yet passed to the research manager.

All horizons include CPI and core PCE year-over-year inflation, the effective
funds rate, 10-year yield and 10y–2y spread. Short and medium also include
monthly inflation. Medium and long include unemployment and the change in YoY
inflation versus three and twelve months earlier, respectively. Rates and
spreads change in basis points; unemployment and YoY inflation changes use
percentage points. Long also reports whether the spread is inverted.
Comparison dates and the actual FRED vintage accompany findings. A vintage is
not an individual release timestamp. Missing references remain unavailable;
no shorter period is substituted. Values retain calculation precision and
non-finite numbers are excluded.

The structured cache has a separate version from the existing Markdown cache,
retains complete observations and uses the same vintage and date boundaries.
FRED vintage pinning does not establish intraday availability.

Structured cache entries are accepted only when their series, vintage and window
match the request and their observation rows have valid structure. Corrupt cache
entries are fetched again. Calculations independently reject mismatched series
and vintages after the analysis date. When the newest reported observation is
non-numeric or non-finite, a previous valid observation is retained with an
explicit partial-data warning; normal FRED missing-value markers are not treated
as corrupt observations. Report comparisons are limited to the horizon and its
supported shorter periods. Short-horizon local findings omit the unemployment
request; the full report continues to collect all six series.
