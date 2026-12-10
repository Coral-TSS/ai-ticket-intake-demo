"""Provider selection and grounding. These tests never call a live model."""

from __future__ import annotations

from intake.ai.openai_provider import OpenAIProvider
from intake.ai.provider import get_provider
from intake.ai.stub import StubProvider


def test_default_provider_is_stub():
    provider = get_provider()
    assert isinstance(provider, StubProvider)
    assert provider.relevance("Please join us for lunch") < 0.55


def test_openai_without_key_falls_back_to_stub(monkeypatch):
    monkeypatch.delenv("INTAKE_DISABLE_NETWORK", raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    provider = get_provider()
    assert isinstance(provider, StubProvider)
    assert provider.fallback_reason
    assert "LLM_API_KEY" in provider.fallback_reason


def test_unknown_provider_falls_back_to_stub(monkeypatch):
    monkeypatch.delenv("INTAKE_DISABLE_NETWORK", raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "not-a-real-provider")
    provider = get_provider()
    assert isinstance(provider, StubProvider)
    assert "Unknown" in (provider.fallback_reason or "")


def test_failed_relevance_stays_below_the_related_threshold():
    provider = OpenAIProvider(
        api_key="sk-test",
        model="gpt-4o-mini",
        base_url="https://example.invalid/v1",
    )
    assert provider.relevance("Team lunch Friday, no IT issue") < 0.55


def test_unparsed_relevance_score_stays_below_the_related_threshold(monkeypatch):
    monkeypatch.delenv("INTAKE_DISABLE_NETWORK", raising=False)
    provider = OpenAIProvider(
        api_key="sk-test",
        model="gpt-4o-mini",
        base_url="https://example.invalid/v1",
    )
    monkeypatch.setattr(provider, "_chat", lambda *args, **kwargs: {"score": "not-a-number"})
    assert provider.relevance("Outlook cannot send mail") < 0.55


def test_live_provider_tool_call_is_traced_without_network(monkeypatch):
    """A scripted chat response exercises the tool loop. httpx.post is patched."""
    monkeypatch.delenv("INTAKE_DISABLE_NETWORK", raising=False)
    from intake.trace import begin_trace, end_trace

    calls = {"n": 0}

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            calls["n"] += 1
            if calls["n"] == 1:
                return {
                    "choices": [
                        {
                            "message": {
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "function": {
                                            "name": "search_knowledge_base",
                                            "arguments": '{"query": "printer jam"}',
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                }
            return {"choices": [{"message": {"content": '{"score": 0.2, "keywords": ["printer"]}'}}]}

    monkeypatch.setattr("httpx.post", lambda *args, **kwargs: Response())
    provider = OpenAIProvider(
        api_key="sk-test",
        model="deepseek-flash",
        base_url="https://api.deepseek.com",
    )
    steps, token = begin_trace()
    try:
        score = provider.relevance("printer jam on the third floor")
    finally:
        end_trace(token)
    assert score == 0.2
    assert calls["n"] == 2
    tool_steps = [step for step in steps if step.get("tool") == "search_knowledge_base"]
    assert tool_steps
    assert tool_steps[0]["source"] == "model"
    assert tool_steps[0]["model"] == "deepseek-flash"
    assert any("Printer" in line or "printer" in line for line in tool_steps[0]["data_read"])


def test_network_disabled_does_not_invent_a_device():
    provider = OpenAIProvider(
        api_key="sk-test",
        model="gpt-4o-mini",
        base_url="https://example.invalid/v1",
    )
    result = provider.extract_field("printer", "Something is broken", "device")
    assert result.value is None
    assert result.confidence == 0.0


def test_ungrounded_device_is_dropped(monkeypatch):
    monkeypatch.delenv("INTAKE_DISABLE_NETWORK", raising=False)
    provider = OpenAIProvider(
        api_key="sk-test",
        model="gpt-4o-mini",
        base_url="https://example.invalid/v1",
    )
    monkeypatch.setattr(
        provider,
        "_chat",
        lambda *args, **kwargs: {
            "value": "3F-HP-402",
            "confidence": 0.99,
            "evidence": ["3F-HP-402"],
        },
    )
    result = provider.extract_field("printer", "Something is broken", "device")
    assert result.value is None
    assert result.confidence == 0.0


def test_grounded_summary_is_kept(monkeypatch):
    monkeypatch.delenv("INTAKE_DISABLE_NETWORK", raising=False)
    provider = OpenAIProvider(
        api_key="sk-test",
        model="gpt-4o-mini",
        base_url="https://example.invalid/v1",
    )
    monkeypatch.setattr(
        provider,
        "_chat",
        lambda *args, **kwargs: {
            "value": "Printer is broken",
            "confidence": 0.8,
            "evidence": ["Something is broken"],
        },
    )
    result = provider.extract_field(
        "printer",
        "Something is broken with the printer",
        "summary",
    )
    assert result.value == "Printer is broken"
    assert result.evidence == ["Something is broken"]


def test_invented_asset_in_clarification_uses_template(monkeypatch):
    monkeypatch.delenv("INTAKE_DISABLE_NETWORK", raising=False)
    provider = OpenAIProvider(
        api_key="sk-test",
        model="gpt-4o-mini",
        base_url="https://example.invalid/v1",
    )
    monkeypatch.setattr(
        provider,
        "_chat",
        lambda *args, **kwargs: {"text": "Please reboot printer 3F-HP-402 now."},
    )
    text = provider.render_clarification(
        contact="Alex",
        missing=["device"],
        ambiguous=["summary"],
        original="Something is broken with the printer",
    )
    assert "3F-HP-402" not in text
    assert "Which printer" in text
