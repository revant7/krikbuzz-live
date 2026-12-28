import asyncio
import json
from collections import deque

import httpx

from backend.app import llm


def set_llm_environment(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_BASE_URL", "https://provider.example/v1")
    monkeypatch.setenv("LLM_MODEL", "test-model")


def install_transport(monkeypatch, handler):
    real_client = httpx.AsyncClient

    def factory(**kwargs):
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(llm.httpx, "AsyncClient", factory)


def test_openai_compatible_provider_request_uses_config_and_extracts_text(monkeypatch):
    set_llm_environment(monkeypatch)
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "score"}}]},
        )

    install_transport(monkeypatch, handler)
    result = asyncio.run(llm.complete("system", "user question"))

    assert result == "score"
    request = requests[0]
    assert str(request.url) == "https://provider.example/v1/chat/completions"
    assert request.headers["Authorization"] == "Bearer test-key"
    body = json.loads(request.content)
    assert body["model"] == "test-model"
    assert body["messages"] == [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "user question"},
    ]


def test_llm_rate_limit_falls_back_without_propagating_provider_error(monkeypatch):
    set_llm_environment(monkeypatch)
    install_transport(
        monkeypatch,
        lambda request: httpx.Response(429, json={"error": "rate limited"}),
    )
    assert asyncio.run(llm.complete("system", "user")) is None
    assert asyncio.run(llm.moderate_text("Nice game")) is True
    assert asyncio.run(llm.moderate_text("kill yourself")) is False


def test_local_request_cap_uses_fallback_without_calling_provider(monkeypatch):
    set_llm_environment(monkeypatch)
    monkeypatch.setenv("LLM_MAX_REQUESTS_PER_MINUTE", "1")
    monkeypatch.setattr(llm, "_request_timestamps", deque())
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    install_transport(monkeypatch, handler)
    assert asyncio.run(llm.complete("system", "first")) == "OK"
    assert asyncio.run(llm.complete("system", "second")) is None
    assert len(requests) == 1


def test_deterministic_moderation_is_used_without_provider(monkeypatch):
    for key in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"):
        monkeypatch.delenv(key, raising=False)
    assert asyncio.run(llm.moderate_text("Nice shot, Falcons")) is True
    assert asyncio.run(llm.moderate_text("go die")) is False


def test_grounded_question_uses_provider_with_only_stored_facts(monkeypatch):
    calls = []

    async def fake_complete(system, user, max_tokens):
        calls.append((system, user, max_tokens))
        return "score"

    monkeypatch.setattr(llm, "complete", fake_complete)
    facts = {"score": 12, "wickets": 1, "venue": "Krikbuzz Arena"}
    selected = asyncio.run(llm.grounded_intent("What is the score?", facts, ("score", "venue")))
    assert selected == "score"
    assert '"score": 12' in calls[0][1]
    assert '"Krikbuzz Arena"' in calls[0][1]


def test_configured_moderation_honors_provider_decision_on_ordinary_text(monkeypatch):
    async def fake_complete(system, user, max_tokens):
        return '{"allowed": false}'

    monkeypatch.setattr(llm, "complete", fake_complete)
    assert asyncio.run(llm.moderate_text("ordinary match comment")) is False
