# Analyst architecture

`finbotagents/agents/analysts/` contains the four analyst factories and graph nodes. They orchestrate collection, construct model inputs, invoke the model and publish reports and structured findings. Supporting modules prepare evidence and findings; they do not depend on analyst factories. Providers acquire source data in `dataflows/`, and indicator and price-zone implementations belong to `technical_analysis/`.

```mermaid
flowchart TD
    A[Analyst graph node] --> B[Evidence collection]
    B --> C[Data providers]
    B --> D[Domain calculations]
    D --> E[Structured findings]
    A --> F[Analyst report]
    E --> G[Research Manager context]
    F --> H[Research debate]
    H --> G
```

The graph runs selected analysts in parallel. The Research Manager receives prepared findings and debate context after the analysts finish. `analyst_support/collection.py` supplies cross-analyst evidence loading and context-preserving task submission.

| Domain module | Responsibility |
| --- | --- |
| `fundamentals/evidence.py` | Collect statements and restrict historical periods |
| `fundamentals/data.py` | Select point-in-time facts and normalize values |
| `fundamentals/findings.py` | Assemble horizon-specific findings |
| `fundamentals/growth.py`, `liquidity.py`, `cash_flow.py` | Growth, margins, liquidity and cash-flow calculations |
| `fundamentals/guidance.py`, `quarterly.py`, `valuation.py` | Guidance, quarterly releases and valuation findings |
| `fundamentals/reasons.py` | Explain unavailable source data |
| `market/evidence.py` | Load prices, select completed candles and collect evidence |
| `market/calculations.py` | Prepare indicator and zone calculations |
| `market/findings.py` | Assemble market findings |
| `macro/evidence.py` | Source windows and macro news filtering |
| `macro/findings.py` | Collect observations, calculate and render macro findings |
| `news/deduplication.py` | Deduplicate company and sector news |
| `news/findings.py` | Collect and prepare news evidence and horizon-specific findings |
| `news/insider_sales.py` | Filter and aggregate insider sales |
| `news/rendering.py` | Render insider and social context in reports |

To extend an analyst, add source access in the appropriate provider, deterministic preparation in its support package and orchestration in its analyst factory. Preserve dates, source attribution, findings contracts and model inputs. Place offline tests under `tests/agents/` and reusable fixtures under `tests/support/`; graph tests exercise the integrated flow.

## Research Manager presentation contracts

Each analyst's `presentation.py` defines included and excluded fields and filters unavailable paths. Where needed, `DYNAMIC_FIELDS` defines accepted patterns; market also has separate patterns for unavailable indicators. News article records use path-aware classification: their fields are checked against the renderer's article field contract, not just the global field names. Shared text, numeric and nested-record rendering live in `analyst_support/research_formatting.py`. Market zone position and distance calculations live in `market/calculations.py`; `market/presentation.py` formats their results. News report rendering remains in `news/rendering.py`, separate from manager presentation.

The manager validates analyst, symbol, date and horizon metadata before dispatching. Unknown fields are filtered rather than forwarded to the model. Dynamic contracts cover technical indicator names, macro changes and fundamentals provenance. News coverage notes are accepted only from known news groups and are normalized before rendering; raw provider data stays excluded.

When introducing a finding, make an explicit inclusion or exclusion decision in the relevant presentation contract, including unavailable paths and any dynamic names. Add a realistic builder fixture to `tests/agents/test_presentation_contracts.py` for the relevant horizons and missing-data cases. These checks detect unclassified fields in the exercised builder outputs; keep the fixtures current when adding optional output paths.
