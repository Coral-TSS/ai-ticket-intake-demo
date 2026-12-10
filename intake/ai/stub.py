"""Deterministic fixture provider for tests and the scripted A/B/C walkthrough.

Scenario B intentionally suggests Software / Application at low confidence.
That is the wrong-category edge case. Do not "correct" it here.
"""

from __future__ import annotations

import re

from intake.models import CATEGORIES, FieldSuggestion

_IT_WORDS = (
    "outlook",
    "email",
    "inbox",
    "outbox",
    "printer",
    "vpn",
    "password",
    "laptop",
    "network",
    "wifi",
    "server",
    "login",
    "m365",
    "malware",
    "phishing",
)

_STOP = {
    "a",
    "an",
    "the",
    "and",
    "or",
    "to",
    "of",
    "for",
    "on",
    "in",
    "at",
    "is",
    "it",
    "my",
    "our",
    "with",
    "from",
    "this",
    "that",
    "have",
    "has",
    "been",
    "are",
    "was",
    "please",
    "thanks",
    "thank",
    "you",
    "again",
}


def _text(subject: str, body: str) -> str:
    return f"{subject or ''}\n{body or ''}"


def _current_event():
    from intake.pipeline import current_intake_event

    return current_intake_event.get()


def _scenario_b_domain_evidence() -> str:
    event = _current_event()
    domain = "contoso.com"
    if event is not None and event.from_email and "@" in event.from_email:
        domain = event.from_email.split("@", 1)[1].lower()
    return f"domain={domain}"


def scenario_of(subject: str, body: str) -> str | None:
    blob = _text(subject, body).lower()
    if "outlook" in blob and "outbox" in blob:
        return "A"
    if "printer" in blob and ("broken" in blob or "asap" in blob):
        return "B"
    if "vpn" in blob and ("finance" in blob or "following up" in blob):
        return "C"
    return None


def _quote(source: str, snippet: str) -> list[str]:
    if snippet and snippet.lower() in (source or "").lower():
        return [snippet]
    return []


def render_clarification(
    *,
    contact: str | None = None,
    missing: list[str] | None = None,
    ambiguous: list[str] | None = None,
    original: str | None = None,
) -> str:
    """English clarification draft. Asks questions; does not fill in facts."""
    name = (contact or "").strip() or "there"
    source = original or ""
    if "printer" in source.lower():
        return (
            f"Hi {name},\n"
            "Thanks for reporting the printer issue. To open a complete ticket, "
            "could you please confirm:\n"
            "1) Which printer / location (or asset tag)?\n"
            "2) What exactly happens (error message, paper jam, offline, etc.)?\n"
            "3) How many people are affected right now?\n"
            "— Acme IT Service Desk"
        )

    prompts = {
        "device": "Which device or location (or asset tag) is affected?",
        "impact": "How many people are affected right now?",
        "summary": "What is happening, in one sentence?",
        "description": "What exactly happens, including any error message?",
        "priority": "How urgent is this for your team?",
        "category": "Is this email, network, a device, or something else?",
        "company": "Which company is this for?",
        "contact": "What is the best name and email to reach you?",
        "source": "How did you send this request?",
    }
    lines = [
        f"Hi {name},",
        "Thanks for your message. To open a complete ticket, could you please confirm:",
    ]
    number = 1
    for field_name in missing or []:
        question = prompts.get(field_name)
        if question:
            lines.append(f"{number}) {question}")
            number += 1
    if ambiguous:
        lines.append(
            f"{number}) Please describe the actual fault. The note we have is still unclear."
        )
    lines.append("— Acme IT Service Desk")
    return "\n".join(lines)


def _tokens(text: str) -> set[str]:
    return {tok for tok in re.findall(r"[a-z0-9']+", (text or "").lower()) if tok}


class StubProvider:
    """Rule and fixture provider. No network and no API key."""

    name = "stub"
    model = None
    last_error: str | None = None

    def __init__(self, fallback_reason: str | None = None):
        self.fallback_reason = fallback_reason

    @property
    def label(self) -> str:
        if self.fallback_reason:
            return f"Rules engine (stub) · {self.fallback_reason}"
        return "Rules engine (stub)"

    def relevance(self, text: str) -> float:
        from intake.trace import note_decision_source

        note_decision_source("rule")
        blob = (text or "").lower()
        hits = [word for word in _IT_WORDS if word in blob]
        if "lunch" in blob and not hits:
            return 0.12
        if not hits:
            return 0.15
        return 0.92

    def top_keywords(self, text: str) -> list[str]:
        blob = (text or "").lower()
        return [word for word in _IT_WORDS if word in blob][:6]

    def extract_field(self, subject: str, body: str, field_name: str) -> FieldSuggestion:
        source = _text(subject, body)
        kind = scenario_of(subject, body)
        if kind == "A":
            return self._scenario_a(field_name, source, body)
        if kind == "B":
            return self._scenario_b(field_name, source, body)
        if kind == "C":
            return self._scenario_c(field_name, source, body)
        return self._generic(field_name, subject, body, source)

    def _scenario_a(self, field_name: str, source: str, body: str) -> FieldSuggestion:
        table = {
            "summary": FieldSuggestion(
                "Outlook cannot send or receive emails for Sales team",
                0.92,
                _quote(source, "Outlook on my laptop cannot send or receive emails")
                + _quote(source, "my team in Sales"),
            ),
            "description": FieldSuggestion(
                body.strip(),
                0.90,
                _quote(source, "New messages stay in the Outbox"),
            ),
            "priority": FieldSuggestion(
                "Medium",
                0.86,
                _quote(source, "as soon as possible") + _quote(source, "Two other people"),
            ),
            "category": FieldSuggestion(
                "Email / M365",
                0.91,
                _quote(source, "Outlook cannot send or receive emails"),
            ),
            # Login identity, not a fact copied out of the message body.
            # The directory match fills the company name. Spec table: 0.98 / 0.95.
            "company": FieldSuggestion(None, 0.98, ["portal login / company selection"]),
            "contact": FieldSuggestion(
                (_current_event().portal_user.name if _current_event() and _current_event().portal_user else "Jane Chen"),
                0.95,
                ["portal user"],
            ),
        }
        return table.get(field_name, FieldSuggestion(None, 0.0, []))

    def _scenario_b(self, field_name: str, source: str, body: str) -> FieldSuggestion:
        description = "Something is broken with the printer again, please fix asap."
        table = {
            "summary": FieldSuggestion(
                "Printer issue reported (details unclear)",
                0.62,
                _quote(source, "printer issue"),
            ),
            "description": FieldSuggestion(
                description if description.lower() in source.lower() else body.strip(),
                0.55,
                _quote(source, "Something is broken"),
            ),
            "priority": FieldSuggestion("Medium", 0.55, _quote(source, "asap")),
            "category": FieldSuggestion(
                "Software / Application",
                0.48,
                _quote(source, "printer issue"),
            ),
            "contact": FieldSuggestion("Alex", 0.50, _quote(source, "Alex")),
            # Domain match confidence from the spec table. The company name is
            # filled by validate_customer and this 0.86 is not raised to 0.90.
            "company": FieldSuggestion(None, 0.86, [_scenario_b_domain_evidence()]),
        }
        return table.get(field_name, FieldSuggestion(None, 0.0, []))

    def _scenario_c(self, field_name: str, source: str, body: str) -> FieldSuggestion:
        table = {
            "summary": FieldSuggestion(
                "VPN drops — Finance cannot connect",
                0.88,
                _quote(source, "VPN drops") + _quote(source, "Finance team cannot connect"),
            ),
            "description": FieldSuggestion(
                body.strip(),
                0.88,
                _quote(source, "lasted two hours"),
            ),
            "priority": FieldSuggestion("High", 0.85, _quote(source, "two hours")),
            "category": FieldSuggestion("Network / VPN", 0.90, _quote(source, "VPN")),
            "impact": FieldSuggestion(
                "whole Finance team",
                0.85,
                _quote(source, "the whole Finance team"),
            ),
        }
        return table.get(field_name, FieldSuggestion(None, 0.0, []))

    def _generic(self, field_name: str, subject: str, body: str, source: str) -> FieldSuggestion:
        if field_name == "summary" and (subject or "").strip():
            return FieldSuggestion(subject.strip(), 0.72, _quote(source, subject.strip()))
        if field_name == "description" and (body or "").strip():
            sentence = body.strip().split("\n")[0][:240]
            return FieldSuggestion(body.strip(), 0.70, _quote(source, sentence[:80]))
        if field_name == "category":
            return self.classify_category(subject, body, CATEGORIES)
        if field_name == "priority":
            return self.classify_priority(body)
        if field_name == "contact":
            match = re.search(r"thanks[, ]+([A-Z][a-z]+)", body or "", flags=re.IGNORECASE)
            if match and match.group(1).lower() in source.lower():
                return FieldSuggestion(match.group(1), 0.55, [match.group(1)])
        return FieldSuggestion(None, 0.0, [])

    def similarity(self, summary, description, other_summary, other_description) -> float:
        left = f"{summary or ''} {description or ''}".lower()
        right = f"{other_summary or ''} {other_description or ''}".lower()
        if "vpn" in left and "vpn" in right:
            return 0.91
        if "outlook" in left or "email" in left:
            return 0.22
        if "printer" in left:
            return 0.10
        left_tokens = _tokens(left) - _STOP
        right_tokens = _tokens(right) - _STOP
        if not left_tokens or not right_tokens:
            return 0.0
        overlap = len(left_tokens & right_tokens)
        union = len(left_tokens | right_tokens)
        return round(overlap / union, 2) if union else 0.0

    def same_source(self, draft, ticket) -> bool:
        email = (getattr(draft, "source_from", None) or "").strip().lower()
        ticket_email = (getattr(ticket, "contact_email", None) or "").strip().lower()
        if email and ticket_email and email == ticket_email:
            return True
        contact = draft.fields.get("contact") if getattr(draft, "fields", None) else None
        name = (contact.value or "").strip().lower() if contact is not None else ""
        local = ticket_email.split("@")[0].replace(".", " ") if ticket_email else ""
        return bool(name and local and name == local)

    def detect_new_info(self, draft, ticket) -> bool:
        parts = []
        fields = getattr(draft, "fields", {}) or {}
        for key in ("summary", "description", "impact"):
            field = fields.get(key)
            if field is not None and field.value:
                parts.append(field.value)
        incoming = _tokens(" ".join(parts)) - _STOP
        existing = _tokens(f"{ticket.summary} {ticket.description}") - _STOP
        novel = {tok for tok in (incoming - existing) if len(tok) > 3}
        return len(novel) >= 3

    def classify_category(self, subject: str, body: str, categories=None) -> FieldSuggestion:
        source = _text(subject, body)
        kind = scenario_of(subject, body)
        if kind == "A":
            return self._scenario_a("category", source, body)
        if kind == "B":
            return self._scenario_b("category", source, body)
        if kind == "C":
            return self._scenario_c("category", source, body)
        blob = source.lower()
        rules = (
            (("malware", "phish", "ransomware", "breach"), "Security Incident", 0.84),
            (("outlook", "inbox", "outbox", "m365"), "Email / M365", 0.86),
            (("vpn", "wifi", "network"), "Network / VPN", 0.86),
            (("printer",), "Hardware / Printer", 0.84),
            (("laptop", "desktop", "pc"), "Hardware / PC", 0.78),
        )
        for words, label, score in rules:
            for word in words:
                if word in blob:
                    return FieldSuggestion(label, score, _quote(source, word))
        return FieldSuggestion("Other", 0.50, [])

    def classify_priority(self, body: str, priorities=None, subject: str = "") -> FieldSuggestion:
        source = _text(subject, body)
        kind = scenario_of(subject, body)
        if kind == "A":
            return self._scenario_a("priority", source, body)
        if kind == "B":
            return self._scenario_b("priority", source, body)
        if kind == "C":
            return self._scenario_c("priority", source, body)
        blob = (body or "").lower()
        if any(word in blob for word in ("critical", "all users", "cannot connect")):
            quote = next(
                (word for word in ("critical", "cannot connect", "all users") if word in blob),
                "",
            )
            return FieldSuggestion("High", 0.80, _quote(body or "", quote))
        if "asap" in blob or "as soon as possible" in blob:
            snippet = "asap" if "asap" in blob else "as soon as possible"
            return FieldSuggestion("Medium", 0.72, _quote(body or "", snippet))
        return FieldSuggestion("Low", 0.60, [])

    def render_clarification(self, **kwargs) -> str:
        return render_clarification(**kwargs)
