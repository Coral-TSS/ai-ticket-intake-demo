"""Provider selection and grounding. These tests never call a live model."""

from __future__ import annotations

import json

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


_TEAMS_SUBJECT = "Teams calls have no audio"
_TEAMS_BODY = (
    "Starting this morning, I cannot hear anyone on Microsoft Teams calls, "
    "and they cannot hear me. The microphone and speakers work in other apps. "
    "I restarted Teams and the laptop, and the problem is still there. Please help."
)
_TOOL_ROUNDS = (
    ("lookup_customer", '{"from_email": "jane.chen@contoso.com"}'),
    ("get_gate_rules", "{}"),
    ("search_knowledge_base", '{"query": "Teams audio"}'),
    ("lookup_customer", '{"from_email": "jane.chen@contoso.com"}'),
)
_TEAMS_FIELDS = {
    "summary": {
        "value": "Teams calls have no audio",
        "confidence": 0.91,
        "evidence": ["Teams calls have no audio"],
    },
    "description": {
        "value": "Cannot hear anyone on Microsoft Teams calls, and they cannot hear the caller.",
        "confidence": 0.88,
        "evidence": [
            "I cannot hear anyone on Microsoft Teams calls, and they cannot hear me."
        ],
    },
}


class _ScriptedResponse:
    def __init__(self, body: dict):
        self._body = body

    def raise_for_status(self):
        return None

    def json(self):
        return self._body


def _script_tool_rounds_then(monkeypatch, final_content: str) -> list[dict]:
    """Return tool calls for every tools-on request, and final_content when tools are off."""
    payloads: list[dict] = []

    def fake_post(url, headers=None, json=None, timeout=None):  # noqa: A002
        payload = json or {}
        payloads.append(payload)
        if "tools" in payload:
            index = sum(1 for item in payloads if "tools" in item)
            name, arguments = _TOOL_ROUNDS[(index - 1) % len(_TOOL_ROUNDS)]
            message = {
                "content": "",
                "tool_calls": [
                    {
                        "id": f"call_{index}",
                        "type": "function",
                        "function": {"name": name, "arguments": arguments},
                    }
                ],
            }
        else:
            message = {"content": final_content}
        return _ScriptedResponse({"choices": [{"message": message}]})

    monkeypatch.setattr("httpx.post", fake_post)
    return payloads


def _trace_text(steps: list[dict]) -> str:
    parts = []
    for step in steps:
        parts.append(
            " ".join(
                str(step.get(key) or "")
                for key in ("step", "outcome", "detail")
            )
        )
    return "\n".join(parts)


def test_tool_rounds_then_json_fills_summary_and_description(monkeypatch):
    """Tool calls for every allowed round must not leave summary and description empty.

    The model returns a tool call on each tools-on round and the field JSON
    only after tools are turned off. The trace and banner must not claim the
    model was unavailable.
    """
    monkeypatch.delenv("INTAKE_DISABLE_NETWORK", raising=False)
    from intake.trace import begin_trace, end_trace

    payloads = _script_tool_rounds_then(monkeypatch, json.dumps(_TEAMS_FIELDS))
    provider = OpenAIProvider(
        api_key="sk-test",
        model="deepseek-flash",
        base_url="https://api.deepseek.com",
    )
    steps, token = begin_trace()
    try:
        summary = provider.extract_field(_TEAMS_SUBJECT, _TEAMS_BODY, "summary")
        description = provider.extract_field(_TEAMS_SUBJECT, _TEAMS_BODY, "description")
    finally:
        end_trace(token)

    assert len(payloads) == 5
    assert sum(1 for item in payloads if "tools" in item) == 4
    assert "tools" not in payloads[-1]
    final_messages = payloads[-1]["messages"]
    assert any(item.get("role") == "tool" for item in final_messages)
    assert _TEAMS_SUBJECT in final_messages[1]["content"]
    nudge = final_messages[-1]
    assert nudge["role"] == "user"
    assert "Tool results are already in this conversation" in nudge["content"]
    assert "Return the field JSON object now" in nudge["content"]

    assert summary.value == "Teams calls have no audio"
    assert summary.confidence == 0.91
    assert description.value
    assert description.confidence == 0.88
    assert provider.fallback_reason is None
    assert provider.last_error is None
    assert "unavailable" not in provider.label.lower()
    traced = _trace_text(steps).lower()
    assert "response received" in traced
    assert "unavailable" not in traced
    assert "no response" not in traced


def test_exhausted_tool_rounds_are_not_labeled_model_unavailable(monkeypatch):
    """A model that keeps responding, but never returns JSON, is not 'unavailable'."""
    monkeypatch.delenv("INTAKE_DISABLE_NETWORK", raising=False)
    from intake.trace import begin_trace, end_trace

    _script_tool_rounds_then(monkeypatch, "I need another tool before I can answer.")
    provider = OpenAIProvider(
        api_key="sk-test",
        model="deepseek-flash",
        base_url="https://api.deepseek.com",
    )
    steps, token = begin_trace()
    try:
        summary = provider.extract_field(_TEAMS_SUBJECT, _TEAMS_BODY, "summary")
    finally:
        end_trace(token)

    assert summary.value is None
    assert summary.confidence == 0.0
    assert provider.fallback_reason
    assert "unavailable" not in provider.fallback_reason.lower()
    assert provider.last_error != "no response"
    traced = _trace_text(steps).lower()
    assert "unavailable" not in traced
    assert "no response" not in traced


def test_transport_failure_is_still_model_unavailable(monkeypatch):
    monkeypatch.delenv("INTAKE_DISABLE_NETWORK", raising=False)
    from intake.trace import begin_trace, end_trace

    def boom(*args, **kwargs):
        raise RuntimeError("connection refused")

    monkeypatch.setattr("httpx.post", boom)
    provider = OpenAIProvider(
        api_key="sk-test",
        model="deepseek-flash",
        base_url="https://api.deepseek.com",
    )
    steps, token = begin_trace()
    try:
        summary = provider.extract_field("printer", "Something is broken", "summary")
    finally:
        end_trace(token)

    assert summary.value is None
    assert any(step.get("outcome") == "Model unavailable" for step in steps)
    assert any("connection refused" in (step.get("detail") or "") for step in steps)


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
