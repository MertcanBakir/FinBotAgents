"""The Responses API only exists on native OpenAI; a custom base_url on the
openai provider must fall back to Chat Completions (#1024)."""

from __future__ import annotations

import httpx
import openai
import pytest

from finbotagents.llm_clients.openai_client import (
    OpenAIClient,
    _is_native_openai_base_url,
)


@pytest.mark.unit
class TestNativeBaseUrl:
    def test_unset_is_native(self):
        assert _is_native_openai_base_url(None) is True
        assert _is_native_openai_base_url("") is True

    def test_openai_hosts_are_native(self):
        assert _is_native_openai_base_url("https://api.openai.com/v1") is True
        assert _is_native_openai_base_url("api.openai.com/v1") is True

    def test_custom_endpoints_are_not_native(self):
        assert _is_native_openai_base_url("http://localhost:1234/v1") is False
        assert _is_native_openai_base_url("https://my-gateway.example.com/v1") is False
        assert _is_native_openai_base_url("https://api.openai.com.evil.com/v1") is False


@pytest.mark.unit
@pytest.mark.parametrize("base_url, endpoint", [
    ("https://api.openai.com/v1", "responses"),
    ("http://localhost:1234/v1", "chat/completions"),
])
def test_openai_request_route(base_url, endpoint):
    requests = []

    def record(request):
        requests.append((request.method, str(request.url)))
        # Stop at the HTTP boundary without depending on response schemas.
        return httpx.Response(400, json={"error": {"message": "test endpoint"}})

    with httpx.Client(transport=httpx.MockTransport(record)) as http:
        llm = OpenAIClient(
            "gpt-5.5", provider="openai", base_url=base_url, api_key="sk-test", http_client=http
        ).get_llm()
        with pytest.raises(openai.BadRequestError):
            llm.invoke("Test")
    assert requests == [("POST", f"{base_url}/{endpoint}")]
