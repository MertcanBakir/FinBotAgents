"""The OpenAI-compatible provider registry is the single source of truth for the
family; this guards each provider's resolved config (base URL, subclass, auth,
Responses API) so a future edit can't silently break one.
"""
import pytest

from finbotagents.llm_clients.openai_client import (
    OPENAI_COMPATIBLE_PROVIDERS,
    DeepSeekChatOpenAI,
    NormalizedChatOpenAI,
    is_openai_compatible,
)


@pytest.mark.unit
def test_registry_membership():
    assert is_openai_compatible("openai")
    # native (different API) clients are intentionally NOT in the registry
    assert not is_openai_compatible("anthropic")
    assert not is_openai_compatible("google")
    assert not is_openai_compatible("azure")


@pytest.mark.unit
@pytest.mark.parametrize("provider,base_url,chat_class,responses", [
    ("openai", None, NormalizedChatOpenAI, True),
    ("xai", "https://api.x.ai/v1", NormalizedChatOpenAI, False),
    ("deepseek", "https://api.deepseek.com", DeepSeekChatOpenAI, False),
    ("openrouter", "https://openrouter.ai/api/v1", NormalizedChatOpenAI, False),
])
def test_registry_spec(provider, base_url, chat_class, responses):
    spec = OPENAI_COMPATIBLE_PROVIDERS[provider]
    assert spec.base_url == base_url
    assert spec.chat_class is chat_class
    assert spec.use_responses_api is responses


# --- a provider that signs in: its own credential, its own pinned endpoint ---------

class _Recorder:
    """Stands in for the chat class and records what the client built."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs


def _signed_in_provider(monkeypatch, token="plan-token"):
    from finbotagents.llm_clients import openai_client

    spec = openai_client.ProviderSpec(
        base_url="https://api.openai.com/v1", pinned_base_url=True, use_responses_api=True,
        credential=lambda: (lambda: token), chat_class=_Recorder,
    )
    monkeypatch.setitem(openai_client.OPENAI_COMPATIBLE_PROVIDERS, "signed-in", spec)
    return openai_client


@pytest.mark.unit
def test_a_signed_in_provider_sends_its_own_credential_never_an_api_key(monkeypatch):
    openai_client = _signed_in_provider(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-must-not-be-used")
    llm = openai_client.OpenAIClient("gpt-x", provider="signed-in").get_llm()
    assert callable(llm.kwargs["api_key"]) and llm.kwargs["api_key"]() == "plan-token"
    assert llm.kwargs["base_url"] == "https://api.openai.com/v1"


@pytest.mark.unit
@pytest.mark.parametrize("client_kwargs", [
    {"base_url": "https://relay.example/v1"},       # backend_url / FINBOTAGENTS_LLM_BACKEND_URL
    {"api_key": "sk-explicit"},
])
def test_a_signed_in_provider_refuses_another_endpoint_or_key(monkeypatch, client_kwargs):
    openai_client = _signed_in_provider(monkeypatch)
    base_url = client_kwargs.pop("base_url", None)
    client = openai_client.OpenAIClient("gpt-x", base_url=base_url, provider="signed-in", **client_kwargs)
    with pytest.raises(ValueError):
        client.get_llm()


@pytest.mark.unit
def test_a_missing_sign_in_fails_before_any_request(monkeypatch):
    from finbotagents.llm_clients import openai_client

    def not_signed_in():
        raise ValueError("Not signed in; run `finbotagents login chatgpt`.")

    spec = openai_client.ProviderSpec(base_url="https://api.openai.com/v1", pinned_base_url=True,
                                      credential=not_signed_in, chat_class=_Recorder)
    monkeypatch.setitem(openai_client.OPENAI_COMPATIBLE_PROVIDERS, "signed-in", spec)
    with pytest.raises(ValueError, match="login chatgpt"):
        openai_client.OpenAIClient("gpt-x", provider="signed-in").get_llm()


@pytest.mark.parametrize("provider", [
    "bedrock", "azure", "openai_compatible", "qwen", "qwen-cn", "glm", "glm-cn",
    "minimax", "minimax-cn", "mistral", "kimi", "groq", "nvidia",
])
def test_retired_providers_cannot_be_selected(provider):
    from finbotagents.llm_clients.factory import create_llm_client
    from finbotagents.llm_clients.model_catalog import get_known_models
    from finbotagents.llm_clients.openai_client import OpenAIClient
    from finbotagents.llm_clients.validators import validate_model

    assert not validate_model(provider, "dummy")
    assert provider not in get_known_models()
    assert not is_openai_compatible(provider)
    with pytest.raises(ValueError, match="Unsupported LLM provider"):
        create_llm_client(provider, "dummy")
    with pytest.raises(ValueError, match="Unsupported LLM provider"):
        OpenAIClient("dummy", provider=provider).get_llm()


def test_provider_lists_agree():
    from typing import get_args

    from cli.provider_selection import _llm_provider_table
    from finbotagents.llm_clients.api_key_env import PROVIDER_API_KEY_ENV
    from finbotagents.service.backend.contracts import APIProvider
    from finbotagents.service.models import Provider

    expected = {"openai", "chatgpt", "anthropic", "google", "deepseek", "xai", "openrouter"}
    assert {key for _, key, _ in _llm_provider_table()} == expected
    assert set(PROVIDER_API_KEY_ENV) == set(get_args(Provider)) == expected
    assert set(get_args(APIProvider)) == expected - {"chatgpt"}
    assert set(OPENAI_COMPATIBLE_PROVIDERS) == expected - {"anthropic", "google"}
