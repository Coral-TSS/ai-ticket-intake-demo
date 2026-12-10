"""OpenAI-compatible chat provider.

Used when LLM_PROVIDER=openai and LLM_API_KEY is set. Any endpoint that
implements POST /chat/completions works via LLM_BASE_URL. Invalid output and
transport errors become empty suggestions so the draft waits for review.
Facts whose evidence is not a verbatim quote of the source text are dropped.

Tool calls are limited to four rounds. If those rounds are used up and there
is still no field JSON, one more request is sent with tools turned off so the
model can answer from the tool results already in the conversation. That
response is not labeled as the model being unavailable.
"""

from __future__ import annotations

import json
import os
import time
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

# Sent only after the tool rounds are exhausted. The tool results are already
# in the conversation; this turn asks for the JSON the caller is waiting on.
_JSON_AFTER_TOOLS = (
    "Tool results are already in this conversation. "
    "Do not call any more tools. "
    "Return the field JSON object now, using those tool results and the original message."
)

_TOOL_ROUNDS = 4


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
        self._bundles: dict[Any, Any] = {}

    @property
    def label(self) -> str:
        base = f"Live model · {self.model}"
        if self.fallback_reason:
            return f"{base} · {self.fallback_reason}"
        return base

    def _endpoint(self) -> str:
        base = self.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return base + "/chat/completions"

    def _chat(self, system: str, user: str) -> dict[str, Any] | None:
        if os.getenv("INTAKE_DISABLE_NETWORK") == "1":
            self.last_error = "Network is disabled"
            return None
        from intake.trace import note_decision_source, record_step
        from intake.tools import TOOL_SPECS, dispatch_tool

        note_decision_source("model")
        try:
            import httpx
        except ImportError as exc:  # pragma: no cover
            self.last_error = str(exc)
            return None

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        use_tools = True
        started = time.perf_counter()
        last_error = "no response"
        model_responded = False
        posted_without_tools = False
        exited_by_break = False

        def post(with_tools: bool) -> dict[str, Any]:
            payload: dict[str, Any] = {
                "model": self.model,
                "temperature": 0,
                "messages": messages,
            }
            if with_tools:
                payload["tools"] = TOOL_SPECS
            else:
                payload["response_format"] = {"type": "json_object"}
            response = httpx.post(
                self._endpoint(),
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=self.timeout,
            )
            response.raise_for_status()
            message = response.json()["choices"][0]["message"]
            if not isinstance(message, dict):
                raise ValueError("model response did not include a message")
            return message

        def accept_json(message: dict[str, Any]) -> dict[str, Any] | None:
            parsed = _parse_json_object(message.get("content") or "")
            record_step(
                step="Model call",
                outcome="Response received" if parsed else "Unreadable model response",
                source="model",
                model=self.model,
                latency_ms=(time.perf_counter() - started) * 1000,
                data_read=[self._endpoint()],
            )
            return parsed

        for _round in range(_TOOL_ROUNDS):
            try:
                message = post(use_tools)
            except Exception as exc:  # noqa: BLE001 - fail soft, then retry without tools
                last_error = str(exc)
                if use_tools:
                    use_tools = False
                    self.fallback_reason = "tool calling was not accepted; retried without tools"
                    continue
                exited_by_break = True
                break
            if not use_tools:
                posted_without_tools = True
            tool_calls = message.get("tool_calls") or []
            if tool_calls:
                model_responded = True
                messages.append(
                    {
                        "role": "assistant",
                        "content": message.get("content") or "",
                        "tool_calls": tool_calls,
                    }
                )
                for call in tool_calls:
                    function = call.get("function") or {}
                    name = function.get("name") or ""
                    raw_args = function.get("arguments") or "{}"
                    try:
                        args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args or {})
                    except json.JSONDecodeError:
                        args = {}
                    result = dispatch_tool(name, args)
                    record_step(
                        step=f"Tool {name}",
                        outcome=_tool_outcome(name, result),
                        source="model",
                        tool=name,
                        tool_input=args,
                        data_read=_tool_data_read(result),
                        model=self.model,
                        latency_ms=(time.perf_counter() - started) * 1000,
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.get("id") or name,
                            "content": json.dumps(result),
                        }
                    )
                continue
            model_responded = True
            parsed = accept_json(message)
            if parsed is not None:
                return parsed
            last_error = "model response was not JSON"
            if use_tools:
                use_tools = False
                continue
            exited_by_break = True
            break

        # The tool rounds ended before any tools-off request could return JSON.
        # Ask once more with tools disabled. When tool results are already in
        # the conversation, tell the model to answer from them now.
        if model_responded and not posted_without_tools and not exited_by_break:
            if any(item.get("role") == "tool" for item in messages):
                messages.append({"role": "user", "content": _JSON_AFTER_TOOLS})
            try:
                message = post(False)
            except Exception as exc:  # noqa: BLE001 - the model did respond earlier
                last_error = str(exc)
            else:
                model_responded = True
                parsed = accept_json(message)
                if parsed is not None:
                    return parsed
                last_error = "model response was not JSON"

        self.last_error = last_error
        if model_responded:
            self.fallback_reason = self.fallback_reason or (
                "model returned no field JSON; unknown fields were left empty"
            )
            outcome = "No field JSON"
        else:
            self.fallback_reason = self.fallback_reason or (
                "model unavailable; unknown fields were left empty"
            )
            outcome = "Model unavailable"
        record_step(
            step="Model call",
            outcome=outcome,
            source="model",
            model=self.model,
            latency_ms=(time.perf_counter() - started) * 1000,
            detail=self.last_error,
        )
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
        key = ("fields", subject or "", body or "")
        if key not in self._bundles:
            system = _SYSTEM.format(categories=", ".join(CATEGORIES))
            user = (
                f"Subject: {subject or ''}\nMessage:\n{body or ''}\n"
                "Return one JSON object. Either a single field "
                '{"value": string or null, "confidence": number, "evidence": [exact quotes]} '
                "or an object keyed by field name, each value in that same shape. "
                "Fields: summary, description, company, priority, category, contact, device, impact. "
                "You may call tools to read the customer directory, open tickets, rules, and knowledge base. "
                "Never invent facts that are not in the message or the tool results."
            )
            self._bundles[key] = self._chat(system, user)
        bundle = self._bundles[key]
        if not isinstance(bundle, dict):
            return FieldSuggestion(None, 0.0, [])
        if "value" in bundle and not any(name in bundle for name in ("summary", "category", "priority", "description")):
            payload = bundle
        else:
            payload = bundle.get(field_name) or {}
            if not isinstance(payload, dict):
                payload = {}
        return grounded_field(
            field_name=field_name,
            value=payload.get("value"),
            confidence=payload.get("confidence") or 0,
            evidence=payload.get("evidence") or [],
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

    def _classify(self, subject: str, body: str) -> dict[str, Any] | None:
        key = ("classify", subject or "", body or "")
        if key not in self._bundles:
            from intake.tools import search_knowledge_base

            passages = search_knowledge_base(f"{subject or ''}\n{body or ''}")
            reading = "\n".join(
                f"- {item['document']} / {item['heading']}: {item['excerpt']}" for item in passages
            ) or "(no matching knowledge passage)"
            self._bundles[key] = self._chat(
                "Classify the IT request using the knowledge passages. "
                'Return {"category": {"value", "confidence", "evidence"}, '
                '"priority": {"value", "confidence", "evidence"}}. '
                f"Categories: {', '.join(CATEGORIES)}. Priorities: {', '.join(PRIORITIES)}. "
                "Evidence must be exact quotes from the customer message. "
                "Do not invent asset tags or counts.",
                f"Subject: {subject or ''}\nMessage:\n{body or ''}\n\nKnowledge passages read:\n{reading}",
            )
        data = self._bundles[key]
        return data if isinstance(data, dict) else None

    def classify_category(self, subject: str, body: str, categories=None) -> FieldSuggestion:
        data = self._classify(subject, body) or {}
        payload = data.get("category") if isinstance(data.get("category"), dict) else data
        suggestion = grounded_field(
            field_name="category",
            value=payload.get("value") if isinstance(payload, dict) else None,
            confidence=(payload.get("confidence") if isinstance(payload, dict) else 0) or 0,
            evidence=(payload.get("evidence") if isinstance(payload, dict) else []) or [],
            source=f"{subject or ''}\n{body or ''}",
        )
        if suggestion.value not in CATEGORIES:
            return FieldSuggestion("Other", 0.4, [])
        return suggestion

    def classify_priority(self, body: str, priorities=None, subject: str = "") -> FieldSuggestion:
        data = self._classify(subject, body) or {}
        payload = data.get("priority") if isinstance(data.get("priority"), dict) else data
        suggestion = grounded_field(
            field_name="priority",
            value=payload.get("value") if isinstance(payload, dict) else None,
            confidence=(payload.get("confidence") if isinstance(payload, dict) else 0) or 0,
            evidence=(payload.get("evidence") if isinstance(payload, dict) else []) or [],
            source=body or "",
        )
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


def _tool_outcome(name: str, result: dict[str, Any]) -> str:
    if name == "search_knowledge_base":
        count = len(result.get("passages") or [])
        return f"Knowledge base returned {count} passage(s)"
    if name == "lookup_customer":
        if result.get("matched"):
            return f"Directory matched {result.get('company_name')}"
        return "Directory had no match"
    if name == "search_existing_tickets":
        return f"Best open ticket {result.get('best_ticket_id') or 'none'}"
    if name == "get_gate_rules":
        return f"Read {len(result.get('rules') or [])} gate rule(s)"
    return name


def _tool_data_read(result: dict[str, Any]) -> list[str]:
    lines = []
    for passage in result.get("passages") or []:
        lines.append(f"{passage.get('document')} · {passage.get('heading')}: {passage.get('excerpt')}")
    for item in result.get("compared") or []:
        lines.append(str(item))
    for item in result.get("checked") or []:
        lines.append(str(item))
    if result.get("company_name"):
        lines.append(f"{result.get('company_id')} {result.get('company_name')} ({result.get('reason')})")
    for rule in result.get("rules") or []:
        lines.append(f"{rule.get('id')} {rule.get('type')}")
    return lines or [json.dumps(result)[:400]]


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
