# Configuration

## Provider changes

Use `openai`, `google`, `anthropic`, `xai`, `deepseek` or `openrouter` for API keys.
Use `chatgpt` for a personal sign-in. OpenRouter model IDs are separate from
the provider identifier.

When upgrading from a retired provider, update `FINBOTAGENTS_LLM_PROVIDER`
and any `FINBOTAGENTS_QUICK_THINK_PROVIDER` or `FINBOTAGENTS_DEEP_THINK_PROVIDER`
overrides. Choose matching model IDs and clear old endpoint overrides before
using a replacement key. The CLI ignores saved preferences for retired providers.
Explicit unsupported provider settings fail instead of selecting a fallback.

Before restarting a hosted backend, remove unsupported entries from
`allowed_models` and update client model selections. Existing connections
remain stored until revoked. Create a new connection for a replacement provider.

## Analysis settings

Interactive model and provider selection live in `cli/model_selection.py` and
`cli/provider_selection.py`; analysis input validation is in `cli/validation.py`.

`finbotagents/default_config.py` defines graph defaults and the environment overrides applied when `DEFAULT_CONFIG` is initialized. `.env.example` documents local environment variables and provider credentials. Do not commit `.env` or credential files. Each `FinBotAgentsGraph` copies its configuration at construction. Data tools use the active analysis settings during a run and return to the caller’s settings when it ends, including on error. Outside a run they use `DEFAULT_CONFIG`.

The CLI and service apply their own selections and request validation. See [local analysis service](local-analysis-service.md) and [personal backend](personal-backend.md) for their contracts and deployment-specific settings.

| Area | Main settings |
| --- | --- |
| Models | `FINBOTAGENTS_LLM_PROVIDER`, `FINBOTAGENTS_QUICK_THINK_LLM`, `FINBOTAGENTS_DEEP_THINK_LLM`; tier-specific provider and endpoint overrides are also supported. |
| Model behavior | `FINBOTAGENTS_TEMPERATURE`, `FINBOTAGENTS_MAX_TOKENS`, `FINBOTAGENTS_LLM_MAX_RETRIES` and provider-specific reasoning settings. |
| Analysis | `FINBOTAGENTS_MAX_DEBATE_ROUNDS`, `FINBOTAGENTS_OUTPUT_LANGUAGE`, `FINBOTAGENTS_BENCHMARK_TICKER`. The horizon is chosen by the request or CLI. |
| Persistence | `FINBOTAGENTS_RESULTS_DIR`, `FINBOTAGENTS_CACHE_DIR`. |
| Data routing | `data_vendors` sets category chains and `tool_vendors` overrides individual tools in the graph configuration. |

Market analysis loads Yahoo prices and can use Tiingo for unavailable or short histories. Indicators are calculated locally. The retired `core_stock_apis` and `technical_indicators` routing keys can be removed from custom configurations. Backtest resume checks preserve the previous default values when computing the settings digest.

The default configuration also includes news limits, recursion limit, holding period and benchmark mapping. Consult `build_default_config()` for their current values and `_ENV_OVERRIDES` for the exact environment-to-key mapping; not every dictionary setting has an environment override. Environment values are coerced against the type of the default and invalid values raise an error. Provider API keys and hosted backend settings have separate configuration paths, documented in `.env.example` and the deployment guides.
