"""OpenAI-compatible chat provider.

Used when LLM_PROVIDER=openai and LLM_API_KEY is set. Any endpoint that
implements POST /chat/completions works via LLM_BASE_URL. Invalid output and
transport errors become empty suggestions so the draft waits for review.
Facts whose evidence is not a verbatim quote of the source text are dropped.
"""

from __future__ import annotations

import json
import os
from typing import Any

from intake.ai.grounding import clarification_invents_facts, grounded_field
from intake.ai.stub import StubProvider, render_clarification
from intake.models import CATEGORIES, PRIORITIES, FieldSuggestion

_SYSTEM = """You extract IT support ticket fields for a managed service provider.
Return a single JSON object and nothing else.
Never invent facts, names, asset tags, locations, counts, or companies that are not written in the message.
Every evidence string must be an exact substring of the message.
If the field is not supported by the message, return {{"value": null, "confidence": 0, "evidence": []}}.
Allowed categories: {categories}.
Allowed priorities: Low, Medium, High, Critical.
"""


class OpenAIProvider:
    name = "openai"

    def __init__(
        self,
        api_key: str,
        model: str,
        base_url: str,
        timeout: float = 30.0,
    ):
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.last_error: str | None = None
        self.fallback_reason: str | None = None
        self._rules = StubProvider()

    @property
    def label(self) -> str:
        if self.fallback_reason:
            return f"OpenAI-compatible ({self.model}); {self.fallback_reason}"
        return f"OpenAI-compatible ({self.model})"

    def _chat(self, system: str, user: str) -> dict[str, Any] | None:
        if os.getenv("INTAKE_DISABLE_NETWORK") == "1":
            self.last_error = "Network is disabled"
            return None
        payload_base = {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        try:
            import httpx
        except ImportError as exc:  # pragma: no cover - httpx is a dependency
            self.last_error = str(exc)
            return None

        last_error = "no response"
        for use_json_mode in (True, False):
            payload = dict(payload_base)
            if use_json_mode:
                payload["response_format"] = {"type": "json_object"}
            try:
                response = httpx.post(
                    f"{self.base_url}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                    timeout=self.timeout,
                )
                response.raise_for_status()
                content = response.json()["choices"][0]["message"]["content"]
                return _parse_json_object(content)
            except Exception as exc:  # noqa: BLE001 - provider must fail soft
                last_error = str(exc)
                continue
        self.last_error = last_error
        self.fallback_reason = "model unavailable; unknown fields were left empty"
        return None

    def relevance(self, text: str) -> float:
        data = self._chat(
            "Score whether the message is an IT support request. "
            'Return {"score": number from 0 to 1, "keywords": [verbatim words from the message]}. '
            "Social or lunch notes score below 0.4. Do not invent keywords.",
            text or "",
        )
        if not data or data.get("score") is None:
            # A failed or unparsed call must not meet the 0.55 related threshold.
            self.last_error = self.last_error or "model response could not be parsed"
            return 0.0
        try:
            score = float(data.get("score"))
        except (TypeError, ValueError):
            self.last_error = "model response could not be parsed"
            return 0.0
        return max(0.0, min(1.0, score))

    def top_keywords(self, text: str) -> list[str]:
        data = self._chat(
            'Return {"keywords": [verbatim words from the message that show it is an IT issue]}.',
            text or "",
        )
        if not data:
            return []
        raw = data.get("keywords") or []
        if not isinstance(raw, list):
            return []
        return [str(item) for item in raw if isinstance(item, str) and item.lower() in (text or "").lower()]

    def extract_field(self, subject: str, body: str, field_name: str) -> FieldSuggestion:
        source = f"{subject or ''}\n{body or ''}"
        system = _SYSTEM.format(categories=", ".join(CATEGORIES))
        user = (
            f"Field name: {field_name}\n"
            f"Subject: {subject or ''}\n"
            f"Message:\n{body or ''}\n"
            'Return {"value": string or null, "confidence": number, "evidence": [exact quotes]}.'
        )
        data = self._chat(system, user)
        if not data:
            return FieldSuggestion(None, 0.0, [])
        return grounded_field(
            field_name=field_name,
            value=data.get("value"),
            confidence=data.get("confidence") or 0,
            evidence=data.get("evidence") or [],
            source=source,
        )

    def similarity(self, summary, description, other_summary, other_description) -> float:
        data = self._chat(
            'Compare two IT tickets. Return {"score": number from 0 to 1} for how likely they are the same issue. '
            "Do not add facts.",
            (
                f"New summary: {summary or ''}\nNew description: {description or ''}\n"
                f"Existing summary: {other_summary or ''}\nExisting description: {other_description or ''}"
            ),
        )
        if not data:
            return 0.0
        try:
            score = float(data.get("score"))
        except (TypeError, ValueError):
            return 0.0
        return max(0.0, min(1.0, score))

    def same_source(self, draft, ticket) -> bool:
        # Identity match is a directory fact, not a generated fact.
        return self._rules.same_source(draft, ticket)

    def detect_new_info(self, draft, ticket) -> bool:
        fields = getattr(draft, "fields", {}) or {}
        description = fields.get("description")
        summary = fields.get("summary")
        data = self._chat(
            'Does the new message add facts that are not already in the existing ticket? '
            'Return {"has_new_info": true or false}. Do not invent those facts.',
            (
                f"New summary: {getattr(summary, 'value', '') or ''}\n"
                f"New description: {getattr(description, 'value', '') or ''}\n"
                f"Existing summary: {ticket.summary}\nExisting description: {ticket.description}"
            ),
        )
        if not data or "has_new_info" not in data:
            return self._rules.detect_new_info(draft, ticket)
        return bool(data.get("has_new_info"))

    def classify_category(self, subject: str, body: str, categories=None) -> FieldSuggestion:
        suggestion = self.extract_field(subject, body, "category")
        if suggestion.value not in CATEGORIES:
            return FieldSuggestion("Other", 0.4, [])
        return suggestion

    def classify_priority(self, body: str, priorities=None, subject: str = "") -> FieldSuggestion:
        suggestion = self.extract_field(subject, body, "priority")
        if suggestion.value not in PRIORITIES:
            return FieldSuggestion("Low", 0.4, [])
        return suggestion

    def render_clarification(self, **kwargs) -> str:
        original = kwargs.get("original") or ""
        missing = ", ".join(kwargs.get("missing") or [])
        ambiguous = ", ".join(kwargs.get("ambiguous") or [])
        contact = kwargs.get("contact") or "there"
        data = self._chat(
            "Write a short English clarification email for an IT service desk. "
            "Ask only about the missing or unclear fields. Do not invent asset tags, "
            "locations, error codes, or names that are not in the original message. "
            'Return {"text": "..."}.',
            (
                f"Contact: {contact}\nMissing: {missing}\nUnclear: {ambiguous}\n"
                f"Original:\n{original}"
            ),
        )
        text = (data or {}).get("text") if data else None
        if not isinstance(text, str) or not text.strip() or clarification_invents_facts(text, original):
            return render_clarification(**kwargs)
        return text.strip()


def _parse_json_object(content: str) -> dict[str, Any] | None:
    if not content:
        return None
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
        text = text.strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            return None
        try:
            parsed = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            return None
    if not isinstance(parsed, dict):
        return None
    return parsed
