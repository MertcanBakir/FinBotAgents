# News and Macro analysts

Analyses can select `market`, `macro`, `news`, and `fundamentals`.

News collects company and sector headlines, reported insider sales, and
StockTwits messages. Company news and social evidence request
the trailing 30 calendar days. Macro collects six FRED series and global macro
headlines. Independent fetches run concurrently; each analyst invokes its model
once, with no structured-output retry or per-post classification calls.

The Yahoo sector search excludes the global macro query list. Alpha Vantage
does not support this free-text sector query and reports that source unavailable
instead of silently substituting global macro headlines.

The social window is a request, not guaranteed historical coverage. StockTwits
serves recent messages and is not an
archival source. Reports must state actual coverage and missing sources and must
not call a few minutes of messages a monthly trend. Social direction is qualitative;
news events are described once and compared with social reaction rather than repeated.

The social evidence excludes author usernames and redacts @handles in message
bodies. Python supplies the eligible pool size, sampled size, label counts and
ratios, and the sampled timestamp span. Investor Reaction uses one sample-summary
line, up to three themes and a short direction/confidence assessment. Python
inserts the sample line; the model produces only themes and its assessment. Up to eight
cursor pages are fetched within a ten-second request-time budget. Message IDs
are deduplicated and only Bullish/Bearish-tagged posts with timestamps are eligible.
Up to 30 are selected without replacement across six equal-duration bins over
the observed labeled pool, with random selection within bins. Empty bins receive
no fabricated posts; sparse pools yield fewer than 30 messages. Ratios describe
this label-only, time-balanced sample, not all users or the full stream.

Insider sales are summarized in Python by person, role and explicitly supplied
currency, with the latest transaction and recent-window records. Missing values
are flagged; missing or blank currencies default to USD, while explicit currencies are preserved.
The table includes a calculated share-weighted average price using records
with positive shares and a reported value or unit price. Python renders this table directly,
without passing the sales rows or aggregates to the model. There is no coverage
column or important-sales ranking. A partial-price average gets a small footnote
marker; the method and limitations are a single sentence. When currency defaults
to USD, this assumption is stated in that note.

One model call generates news, social themes and new developments to watch using
fixed section markers; Python inserts the numerical sections afterward. Verification
warnings are brief labels and remaining coverage limits use one short note, rather
than repeated paragraphs. The catalysts section must not recap news already covered.
Exact duplicate transaction records are collapsed. Company and sector news use
one structured deduplication pass for the report and findings: canonical URL or
publisher, normalized headline and publication day identify equivalent records.
Different publication days and different known revision timestamps remain distinct.
Matching URL and publisher/title keys are combined transitively, independent of
record order, with alternate links and headlines retained.
Source groups are preserved, and each group reports returned, duplicate and
retained counts. Distinct reporting about the same event remains available.

The analyst stores deterministic `news_key_findings` on the state. The local
`key-findings --analysts news` command uses the same collection and calculations
without a model call. Article metadata is extracted before rendering. Instrument
and sector query origins remain distinct, and search coverage is unknown. A
30-day request does not establish a 30-day historical archive. Sector search is
skipped when classification is unavailable. Short-horizon social findings use
the retrieved, deduplicated labeled pool; the report keeps its separate random
sample. Insider windows are 30, 90 and 180 days, subject to provider availability
and historical disclosure guards. Categories and event importance are not inferred
from keywords. Findings are not yet sent to the research manager.

Identity is resolved once and its structured fields are retained in graph state.
The current sector and industry are not used for historical runs because they
have no point-in-time vintage. Provider errors, missing credentials, unsupported
sector queries, and historical disclosure restrictions have distinct failure
reasons when the source supplies enough information to distinguish them.
The findings record discarded invalid publication dates and known later revisions.
An `available` source has returned usable evidence, but `coverage: unknown`
does not imply an exhaustive archive. An incomplete fetch or missing insider
amount or invalid insider transaction or filing dates makes the overall finding
`partial`; if all candidate sales have invalid dates their count is null, not zero.
An invalid filing date is counted only for windows containing its transaction;
an invalid transaction date remains relevant to every window because its timing
cannot be determined.
Timestamps use UTC day boundaries; the configured 30-day lookback includes both
endpoint dates. News lookbacks come from horizon configuration; the social lookback
is configured separately. Different news windows are queried separately when a
combined request could lose newer articles to a provider limit.

The graph publishes `macro_report`, and the service section code is `macro`.
Research agents consume the macro report and the combined news report.
