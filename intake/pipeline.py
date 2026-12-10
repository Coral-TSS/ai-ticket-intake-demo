"""Intake pipeline (spec sections 3.1 and 4.1–4.10).

AI steps are injected callables. When a caller does not inject one, the
configured provider is used. The test suite injects fixtures and sets
INTAKE_DISABLE_NETWORK so it never calls a live model.
"""

from __future__ import annotations

import contextvars
import logging
import re
from datetime import datetime, timezone
from html import unescape
from types import SimpleNamespace
from typing import Any, Callable, Optional
from uuid import uuid4

from intake.trace import (
    active_trace,
    attach_trace,
    begin_trace,
    decision_source,
    end_trace,
    record_step,
)
from intake.tools import (
    get_gate_rules,
    lookup_customer,
    search_existing_tickets,
    search_knowledge_base,
    set_tool_runtime,
)
from intake.models import (
    AMBIGUOUS_MARKERS,
    CATEGORIES,
    P0_REQUIRED,
    PRIORITIES,
    TARGET_FIELDS,
    CustomerRecord,
    DraftTicket,
    DuplicateSuggestion,
    FieldSuggestion,
    GateRules,
    IntakeEvent,
    MockExistingTicket,
    PortalUser,
)

logger = logging.getLogger("intake")

# Lets the fixture provider read the portal login or From address while
# extract_field is called with only subject, body, and field name.
current_intake_event: contextvars.ContextVar[IntakeEvent | None] = contextvars.ContextVar(
    "current_intake_event", default=None
)

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")
_P1_FIELDS = ("device", "impact", "contact")


class UnsupportedChannelError(ValueError):
    """receive_and_preprocess: channel is not portal or email."""


class AgentActionError(ValueError):
    """apply_agent_action: the action failed a check (missing P0, no duplicate)."""


def _gen_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:8]}"


def strip_html(text: str) -> str:
    """Remove tags and collapse whitespace. Does not add text."""
    cleaned = _TAG.sub(" ", text or "")
    cleaned = unescape(cleaned)
    return _WS.sub(" ", cleaned).strip()


def min_nonzero(fields: dict[str, FieldSuggestion]) -> float:
    """Minimum confidence among fields whose confidence is greater than zero."""
    scores = []
    for item in fields.values():
        confidence = getattr(item, "confidence", 0) or 0
        if confidence > 0:
            scores.append(confidence)
    return min(scores) if scores else 0.0


def _coerce_field(raw: Any) -> FieldSuggestion:
    if isinstance(raw, FieldSuggestion):
        if raw.evidence is None:
            raw.evidence = []
        return raw
    if isinstance(raw, dict):
        return FieldSuggestion(
            value=raw.get("value"),
            confidence=float(raw.get("confidence") or 0),
            evidence=list(raw.get("evidence") or []),
        )
    raise TypeError("field suggestion must be a FieldSuggestion or a dict")


def _provider():
    from intake.ai.provider import get_provider

    return get_provider()


def _call_log(log_invalid_path: Optional[Callable[..., None]], *args, **kwargs) -> None:
    if log_invalid_path is not None:
        log_invalid_path(*args, **kwargs)
    else:
        logger.info("invalid intake path %s %s", args, kwargs)


# ---------------------------------------------------------------------------
# 4.1
# ---------------------------------------------------------------------------
def receive_and_preprocess(
    input_data: dict[str, Any],
    *,
    now_fn: Optional[Callable[[], Any]] = None,
    send_customer_ack: Optional[Callable[[IntakeEvent], None]] = None,
    enqueue: Optional[Callable[[str, IntakeEvent], None]] = None,
    gen_id: Optional[Callable[[str], str]] = None,
) -> IntakeEvent:
    """Normalize a portal or email sample, ack the customer, then enqueue it."""
    channel = (input_data or {}).get("channel")
    if channel not in ("portal", "email"):
        raise UnsupportedChannelError("unsupported channel in demo")

    event = IntakeEvent(
        event_id="",
        msp_id="acme",
        source="portal" if channel == "portal" else "email",
        received_at=now_fn() if now_fn else datetime.now(timezone.utc),
        raw_subject=(input_data.get("subject") or "").strip(),
        raw_body=strip_html(input_data.get("body") or ""),
        ack_sent=False,
    )
    if channel == "portal":
        user = input_data.get("user") or {}
        event.portal_user = PortalUser(
            name=user.get("name") or "",
            email=user.get("email") or "",
            company_id=user.get("company_id") or "",
        )
    else:
        event.from_email = (input_data.get("from") or "").strip().lower()

    event.event_id = (gen_id or _gen_id)("evt")
    if send_customer_ack is not None:
        send_customer_ack(event)
    event.ack_sent = True
    if enqueue is not None:
        enqueue("analyze", event)
    record_step(
        step="Receive and preprocess",
        outcome=f"Accepted {event.source} message and sent the acknowledgement",
        source="rule",
        tool=None,
        data_read=[
            f"channel={event.source}",
            f"subject={event.raw_subject}",
            f"from={event.from_email or (event.portal_user.email if event.portal_user else '')}",
        ],
        detail=event.event_id,
    )
    return event


# ---------------------------------------------------------------------------
# 4.2
# ---------------------------------------------------------------------------
def is_ticket_related(
    event: IntakeEvent,
    threshold: float = 0.55,
    *,
    relevance_model: Optional[Callable[[str], float]] = None,
    top_keywords: Optional[Callable[[str], list[str]]] = None,
    log_invalid_path: Optional[Callable[..., None]] = None,
) -> dict[str, Any]:
    """Related when score >= threshold. 0.55 is related."""
    text = f"{event.raw_subject}\n{event.raw_body}"
    model = relevance_model or _provider().relevance
    keywords = top_keywords or _provider().top_keywords
    score = float(model(text))
    evidence = list(keywords(text) or [])
    record_step(
        step="Relevance check",
        outcome="Related to IT support" if score >= threshold else "Not an IT support request",
        source=decision_source(),
        confidence=score,
        data_read=[f"keyword: {item}" for item in evidence] or ["no keywords recorded"],
        detail=f"threshold {threshold}",
    )
    if score >= threshold:
        return {"related": True, "score": score, "evidence": evidence}
    _call_log(
        log_invalid_path,
        event,
        reason="not_ticket_related",
        score=score,
        evidence=evidence,
    )
    return {"related": False, "score": score, "evidence": evidence}


# ---------------------------------------------------------------------------
# 4.3
# ---------------------------------------------------------------------------
def structure_ticket(
    event: IntakeEvent,
    *,
    extract_field: Optional[Callable[[str, str, str], Any]] = None,
    min_nonzero_confidence: Optional[Callable[[dict], float]] = None,
) -> DraftTicket:
    """One suggestion per target field. Source comes from the channel."""
    extractor = extract_field or _provider().extract_field
    fields: dict[str, FieldSuggestion] = {}
    token = current_intake_event.set(event)
    try:
        for field_name in TARGET_FIELDS:
            if field_name == "source":
                fields[field_name] = FieldSuggestion(
                    value=event.source,
                    confidence=1.0,
                    evidence=[f"channel={event.source}"],
                )
            else:
                fields[field_name] = _coerce_field(
                    extractor(event.raw_subject, event.raw_body, field_name)
                )
    finally:
        current_intake_event.reset(token)

    score_of = min_nonzero_confidence or min_nonzero
    draft = DraftTicket(
        draft_id=_gen_id("dft"),
        event_id=event.event_id,
        msp_id=event.msp_id,
        fields=fields,
        overall_confidence=float(score_of(fields)),
    )
    draft.source_subject = event.raw_subject
    draft.source_body = event.raw_body
    draft.source_from = event.from_email
    draft.source_channel = event.source
    draft.received_at = event.received_at
    if event.portal_user is not None:
        draft.portal_user_name = event.portal_user.name
        draft.portal_user_email = event.portal_user.email
    record_step(
        step="Structuring",
        outcome=f"Overall confidence {draft.overall_confidence:.2f}",
        source=decision_source(),
        confidence=draft.overall_confidence,
        data_read=[
            f"{name}={field.value if field.value is not None else 'empty'} ({field.confidence:.2f})"
            for name, field in fields.items()
        ],
    )
    return draft


# ---------------------------------------------------------------------------
# 4.4
# ---------------------------------------------------------------------------
class _Match:
    def __init__(self, company_id: str, company_name: str, contact_name: str | None, reason: str):
        self.company_id = company_id
        self.company_name = company_name
        self.contact_name = contact_name
        self.reason = reason


def _domain_of(email: str) -> str:
    parts = (email or "").split("@")
    return parts[-1].lower() if len(parts) == 2 else ""


def _contact_name_for(record: CustomerRecord, email: str | None) -> str | None:
    if not email:
        return None
    for known, name in record.contact_emails.items():
        if known.lower() == email.lower():
            return name
    return None


def _match_by_company_id(
    customer_db: list[CustomerRecord], company_id: str, contact_name: str | None
) -> _Match | None:
    for record in customer_db:
        if record.company_id == company_id:
            return _Match(
                record.company_id,
                record.company_name,
                contact_name,
                "portal login / company selection",
            )
    return None


def _match_by_domain(
    customer_db: list[CustomerRecord], domain: str, email: str | None
) -> _Match | None:
    if not domain:
        return None
    for record in customer_db:
        if domain in [item.lower() for item in record.domains]:
            return _Match(
                record.company_id,
                record.company_name,
                _contact_name_for(record, email),
                f"domain={domain}",
            )
    return None


def _match_by_contact_email(
    customer_db: list[CustomerRecord], email: str
) -> _Match | None:
    for record in customer_db:
        name = _contact_name_for(record, email)
        if name:
            return _Match(record.company_id, record.company_name, name, f"contact email {email}")
    return None


def validate_customer(
    event: IntakeEvent,
    draft: DraftTicket,
    customer_db: list[CustomerRecord],
    *,
    log_invalid_path: Optional[Callable[..., None]] = None,
) -> dict[str, Any]:
    """First non-empty match wins: portal company id, then domain, then contact."""
    found = lookup_customer(
        company_id=event.portal_user.company_id if event.portal_user else None,
        from_email=event.from_email,
        portal_name=event.portal_user.name if event.portal_user else None,
        customer_db=customer_db,
    )
    candidates: list[_Match | None] = []
    if event.portal_user is not None:
        candidates.append(
            _match_by_company_id(
                customer_db,
                event.portal_user.company_id,
                event.portal_user.name or None,
            )
        )
    if event.from_email:
        domain = _domain_of(event.from_email)
        candidates.append(_match_by_domain(customer_db, domain, event.from_email))
        candidates.append(_match_by_contact_email(customer_db, event.from_email))

    matched: _Match | None = None
    for candidate in candidates:
        if candidate is not None:
            matched = candidate
            break

    if matched is None:
        _call_log(log_invalid_path, event, reason="not_msp_customer")
        record_step(
            step="Customer validation",
            outcome="Not an Acme IT customer",
            source="lookup",
            tool="lookup_customer",
            tool_input={
                "company_id": event.portal_user.company_id if event.portal_user else None,
                "from_email": event.from_email,
            },
            data_read=[f"customer directory: {item}" for item in found.get("checked") or []]
            or ["customer directory: no match"],
        )
        return {"valid": False}

    company = draft.fields["company"]
    company.value = matched.company_name
    # Spec section 4.4 floors an empty company confidence at 0.9.
    # A confidence the extractor already set (scenario tables: portal 0.98,
    # email domain 0.86) is kept so the directory match does not overwrite it.
    if not company.confidence:
        company.confidence = max(company.confidence or 0, 0.9)
    if not company.evidence:
        company.evidence.append(matched.reason)

    contact = draft.fields["contact"]
    # Spec section 4.4 fills the contact name only. It does not change confidence.
    if matched.contact_name and contact.value is None:
        contact.value = matched.contact_name
        if not contact.evidence:
            contact.evidence.append(matched.reason)

    draft.company_id = matched.company_id
    record_step(
        step="Customer validation",
        outcome=f"Matched {matched.company_name}",
        source="lookup",
        confidence=draft.fields["company"].confidence,
        tool="lookup_customer",
        tool_input={
            "company_id": event.portal_user.company_id if event.portal_user else None,
            "from_email": event.from_email,
        },
        data_read=[
            f"customer directory: {matched.company_id} {matched.company_name}",
            f"match reason: {matched.reason}",
            *[f"checked {item}" for item in found.get("checked") or []],
        ],
    )
    return {"valid": True, "company_id": matched.company_id}


# ---------------------------------------------------------------------------
# 4.5
# ---------------------------------------------------------------------------
def _received_sort_key(item: DraftTicket) -> str:
    received = getattr(item, "received_at", None)
    if isinstance(received, datetime):
        return received.isoformat()
    return ""


def _field_text(item: DraftTicket, name: str) -> str:
    field = item.fields.get(name) if item.fields else None
    if field is None or field.value is None:
        return ""
    return str(field.value)


def _pending_draft_candidates(
    drafts: list[DraftTicket] | None,
    *,
    exclude_draft_id: str | None,
) -> list[MockExistingTicket]:
    """Score earlier pending intakes with the same shape as an open ticket.

    The draft being checked is omitted. Any status other than pending review
    is omitted, because a submitted intake is already an open ticket.
    Oldest first, so an equal score keeps the earlier request.
    """
    waiting: list[DraftTicket] = []
    for item in drafts or []:
        if getattr(item, "status", None) != "pending_review":
            continue
        if exclude_draft_id and item.draft_id == exclude_draft_id:
            continue
        waiting.append(item)
    waiting.sort(key=_received_sort_key)
    candidates: list[MockExistingTicket] = []
    for item in waiting:
        contact = getattr(item, "source_from", None) or getattr(item, "portal_user_email", None) or ""
        candidates.append(
            MockExistingTicket(
                id=item.draft_id,
                company_id=item.company_id or "",
                summary=_field_text(item, "summary"),
                description=_field_text(item, "description"),
                category=_field_text(item, "category") or "Other",
                priority=_field_text(item, "priority") or "Medium",
                status="pending_review",
                source=getattr(item, "source_channel", None) or "portal",
                contact_email=str(contact).strip(),
            )
        )
    return candidates


def check_duplicate(
    draft: DraftTicket,
    open_tickets: list[MockExistingTicket],
    threshold: float = 0.80,
    *,
    similarity: Optional[Callable[..., float]] = None,
    same_source: Optional[Callable[..., bool]] = None,
    detect_new_info: Optional[Callable[..., bool]] = None,
    pending_drafts: Optional[list[DraftTicket]] = None,
) -> dict[str, Any]:
    """Highest same-company score against open tickets and pending drafts.

    Below 0.80 clears the duplicate. 0.80 hits. An equal score prefers the
    open ticket, because that target can be attached. A draft is not compared
    with itself.
    """
    provider = None

    def _sim(*args):
        nonlocal provider
        if similarity is not None:
            return similarity(*args)
        if provider is None:
            provider = _provider()
        return provider.similarity(*args)

    def _same(draft_obj, ticket):
        nonlocal provider
        if same_source is not None:
            return same_source(draft_obj, ticket)
        if provider is None:
            provider = _provider()
        return provider.same_source(draft_obj, ticket)

    def _new(draft_obj, ticket):
        nonlocal provider
        if detect_new_info is not None:
            return detect_new_info(draft_obj, ticket)
        if provider is None:
            provider = _provider()
        return provider.detect_new_info(draft_obj, ticket)

    summary = draft.fields["summary"].value
    description = draft.fields["description"].value
    found = search_existing_tickets(
        summary=summary,
        description=description,
        company_id=draft.company_id,
        open_tickets=open_tickets,
        similarity=_sim,
    )
    draft_candidates = _pending_draft_candidates(
        pending_drafts, exclude_draft_id=draft.draft_id
    )
    if draft_candidates:
        draft_found = search_existing_tickets(
            summary=summary,
            description=description,
            company_id=draft.company_id,
            open_tickets=draft_candidates,
            similarity=_sim,
        )
    else:
        draft_found = {
            "best_ticket_id": None,
            "best_summary": None,
            "best_score": 0.0,
            "compared": [],
        }

    ticket_best = next((ticket for ticket in open_tickets if ticket.id == found["best_ticket_id"]), None)
    draft_best = next(
        (ticket for ticket in draft_candidates if ticket.id == draft_found["best_ticket_id"]),
        None,
    )
    ticket_score = float(found["best_score"] or 0.0)
    draft_score = float(draft_found["best_score"] or 0.0)
    compared = list(found["compared"]) + [f"pending draft {line}" for line in draft_found["compared"]]
    tool_input = {"summary": summary, "company_id": draft.company_id}

    # A tie stays with the open ticket so Confirm attach still has a ticket.
    choose_draft = (
        draft_best is not None
        and draft_score >= threshold
        and draft_score > ticket_score
    )
    if choose_draft:
        best = draft_best
        best_score = draft_score
        kind = "pending_draft"
    elif ticket_best is not None and ticket_score >= threshold:
        best = ticket_best
        best_score = ticket_score
        kind = "ticket"
    else:
        record_step(
            step="Duplicate check",
            outcome="No duplicate",
            source="lookup",
            confidence=max(ticket_score, draft_score),
            tool="search_existing_tickets",
            tool_input=tool_input,
            data_read=compared or ["no open tickets compared"],
        )
        draft.duplicate = None
        return {"is_duplicate": False}

    dup_type = "same_source_followup" if _same(draft, best) else "multi_source"
    has_new_info = bool(_new(draft, best))
    action = "attach" if has_new_info else "ignore"
    suggestion = DuplicateSuggestion(
        action=action,
        target_ticket_id=best.id,
        similarity=best_score,
        dup_type=dup_type,
        has_new_info=has_new_info,
        target_kind=kind,
        target_summary=best.summary or "",
    )
    draft.duplicate = suggestion
    draft.requires_human = True
    if kind == "pending_draft":
        outcome = f"Possible duplicate of pending draft {best.id} ({dup_type}, {action})"
        detail = (
            f"new information: {has_new_info}; "
            "attach is not available because the earlier request is still pending review"
        )
    else:
        outcome = f"Possible duplicate {best.id} ({dup_type}, {action})"
        detail = f"new information: {has_new_info}"
    record_step(
        step="Duplicate check",
        outcome=outcome,
        source="lookup",
        confidence=best_score,
        tool="search_existing_tickets",
        tool_input=tool_input,
        data_read=compared,
        detail=detail,
    )
    return {"is_duplicate": True, "suggestion": suggestion}


# ---------------------------------------------------------------------------
# 4.6
# ---------------------------------------------------------------------------
def is_ambiguous(value: str, raw: str) -> bool:
    """Ambiguous when a marker is present and the raw text is shorter than 40 words."""
    value_l = (value or "").lower()
    raw_l = (raw or "").lower()
    word_count = len((raw or "").split())
    for marker in AMBIGUOUS_MARKERS:
        marker_l = marker.lower()
        if marker_l in value_l or marker_l in raw_l:
            if word_count < 40:
                return True
    return False


def _unique(items: list[str]) -> list[str]:
    seen: list[str] = []
    for item in items:
        if item not in seen:
            seen.append(item)
    return seen


def _default_clarification(**kwargs) -> str:
    from intake.ai.stub import render_clarification

    return render_clarification(**kwargs)


def analyze_completeness(
    draft: DraftTicket,
    event: IntakeEvent,
    *,
    render_clarification_template: Optional[Callable[..., str]] = None,
) -> DraftTicket:
    """P0 gaps and ambiguous summaries block completion. P1 gaps are listed only."""
    missing: list[str] = []
    ambiguous: list[str] = []
    raw = event.raw_body or ""
    for name in P0_REQUIRED:
        field = draft.fields[name]
        if field.value is None or str(field.value).strip() == "":
            missing.append(name)
        elif name in ("summary", "description") and is_ambiguous(str(field.value), raw):
            ambiguous.append(name)

    for name in _P1_FIELDS:
        field = draft.fields[name]
        if field.value is None or str(field.value).strip() == "":
            missing.append(name)

    draft.missing_fields = _unique(missing)
    draft.ambiguous_fields = _unique(ambiguous)
    p0_missing = [name for name in draft.missing_fields if name in P0_REQUIRED]
    draft.complete = len(p0_missing) == 0 and len(draft.ambiguous_fields) == 0
    if not draft.complete:
        renderer = render_clarification_template or _default_clarification
        draft.clarification_draft = renderer(
            contact=draft.fields["contact"].value,
            missing=draft.missing_fields,
            ambiguous=draft.ambiguous_fields,
            original=raw,
        )
    else:
        draft.clarification_draft = None
    record_step(
        step="Completeness analysis",
        outcome="Complete" if draft.complete else "Incomplete",
        source="rule",
        data_read=[
            f"missing: {', '.join(draft.missing_fields) or 'none'}",
            f"unclear: {', '.join(draft.ambiguous_fields) or 'none'}",
        ],
        detail="Clarification draft written" if draft.clarification_draft else "No clarification draft",
    )
    return draft


# ---------------------------------------------------------------------------
# 4.7
# ---------------------------------------------------------------------------
def suggest_classification(
    draft: DraftTicket,
    event: IntakeEvent,
    *,
    classify_category: Optional[Callable[..., Any]] = None,
    classify_priority: Optional[Callable[..., Any]] = None,
) -> DraftTicket:
    """Low confidence (< 0.60) or an ambiguous summary needs a person."""
    provider = None
    if classify_category is None or classify_priority is None:
        provider = _provider()
    categorize = classify_category or provider.classify_category
    prioritize = classify_priority or provider.classify_priority
    query = f"{event.raw_subject}\n{event.raw_body}"
    passages = search_knowledge_base(query)
    record_step(
        step="Knowledge retrieval",
        outcome=f"Read {len(passages)} knowledge passage(s)",
        source="lookup",
        tool="search_knowledge_base",
        tool_input={"query": query[:300]},
        data_read=[
            f"{item['document']} ({item['path']}) · {item['heading']}: {item['excerpt']}"
            for item in passages
        ]
        or ["knowledge base: no matching passage"],
    )
    category = _coerce_field(categorize(event.raw_subject, event.raw_body, CATEGORIES))
    priority = _coerce_field(prioritize(event.raw_body, PRIORITIES))
    draft.fields["category"] = category
    draft.fields["priority"] = priority
    draft.citations = [
        {
            "field": "category",
            "document": item["document"],
            "path": item["path"],
            "heading": item["heading"],
            "excerpt": item["excerpt"],
        }
        for item in passages
    ] + [
        {
            "field": "priority",
            "document": item["document"],
            "path": item["path"],
            "heading": item["heading"],
            "excerpt": item["excerpt"],
        }
        for item in passages
    ]
    unclear = (
        category.confidence < 0.60
        or priority.confidence < 0.60
        or "summary" in (draft.ambiguous_fields or [])
    )
    if unclear:
        if "unclear_issue_or_category" not in draft.flags:
            draft.flags.append("unclear_issue_or_category")
        draft.requires_human = True
    record_step(
        step="Category and priority suggestion",
        outcome=f"{category.value} / {priority.value}",
        source=decision_source(),
        confidence=min(category.confidence, priority.confidence),
        tool="search_knowledge_base",
        data_read=[f"{item['document']} · {item['heading']}" for item in passages]
        or ["no knowledge passage"],
        detail="Needs a person" if unclear else "Suggestion recorded",
    )
    return draft


# ---------------------------------------------------------------------------
# 4.8
# ---------------------------------------------------------------------------
def secondary_review(draft: DraftTicket) -> dict[str, Any]:
    """Each P0 field must have a value, evidence, and confidence of at least 0.70."""
    reasons: list[str] = []
    for name in P0_REQUIRED:
        field = draft.fields[name]
        if field.value is None or (isinstance(field.value, str) and field.value.strip() == ""):
            reasons.append(f"{name}:empty")
        elif not field.evidence:
            reasons.append(f"{name}:no_evidence")
        elif field.confidence < 0.70:
            reasons.append(f"{name}:low_confidence")
    return {"ok": len(reasons) == 0, "reasons": reasons}


def evaluate_gate(
    draft: DraftTicket,
    rules: GateRules,
    *,
    notify_staff_pending: Optional[Callable[[DraftTicket], None]] = None,
) -> DraftTicket:
    """Walk every gate. Secondary review runs only after all gates pass."""
    failures: list[str] = []
    rule_lines: list[str] = []
    catalog = get_gate_rules(rules)
    for rule in rules.gates:
        ok = True
        if rule.type == "min_confidence":
            ok = draft.overall_confidence >= rule.value
        elif rule.type == "forbid_category":
            ok = draft.fields["category"].value not in (rule.value or [])
        elif rule.type == "must_complete":
            ok = draft.complete is True
        elif rule.type == "no_unresolved_duplicate":
            ok = draft.duplicate is None
        elif rule.type == "customer_matched":
            ok = draft.company_id is not None
        rule_lines.append(f"{rule.id} ({rule.type}) {'pass' if ok else 'fail'}")
        if not ok:
            failures.append(rule.id)

    draft.gate_failures = failures
    record_step(
        step="Gate evaluation",
        outcome="All gates passed" if not failures else "Blocked: " + ", ".join(failures),
        source="rule",
        tool="get_gate_rules",
        tool_input={"msp_id": rules.msp_id, "rules": catalog},
        data_read=rule_lines,
    )
    if failures:
        draft.route = "pending_review"
        draft.route_reason = list(failures)
        draft.status = "pending_review"
        if notify_staff_pending is not None:
            notify_staff_pending(draft)
        return draft

    reliable = secondary_review(draft)
    record_step(
        step="Secondary review",
        outcome="Passed" if reliable["ok"] else "Failed",
        source="rule",
        data_read=reliable["reasons"] or ["every required field has a value, evidence, and confidence of at least 0.70"],
    )
    if not reliable["ok"]:
        draft.route = "pending_review"
        draft.route_reason = list(reliable["reasons"])
        draft.status = "pending_review"
        if notify_staff_pending is not None:
            notify_staff_pending(draft)
        return draft

    draft.route = "auto_submit"
    draft.route_reason = ["all_gates_passed", "secondary_review_ok"]
    return draft


# ---------------------------------------------------------------------------
# 4.9
# ---------------------------------------------------------------------------
def apply_agent_action(
    draft: DraftTicket,
    action: str,
    edits: dict[str, Any],
    *,
    submit_to_mock_psa_fn: Optional[Callable[..., Any]] = None,
    attach_to_existing: Optional[Callable[..., Any]] = None,
) -> Any:
    """Apply field edits, then submit, attach, reject, ignore, or create new.

    "create_new" is the Create new anyway action: clear the duplicate, then
    submit. The page asks for a second confirmation before it sends this.
    "ignore" sets status to rejected.
    """
    requested = action
    for name, new_value in (edits or {}).items():
        if name not in draft.fields:
            continue
        if new_value == "":
            new_value = None
        old = draft.fields[name].value
        if new_value != old:
            draft.fields[name].value = new_value
            draft.fields[name].confidence = 1.0
            if draft.fields[name].evidence is None:
                draft.fields[name].evidence = []
            draft.fields[name].evidence.append("agent_edit")
            draft.audit.append({"field": name, "from": old, "to": new_value})

    if action == "create_new":
        draft.duplicate = None
        draft.flags = [flag for flag in draft.flags if flag != "duplicate_candidate"]
        action = "submit"

    if action == "submit":
        # An unresolved duplicate cannot become a new ticket. Create new anyway
        # clears the duplicate above, and only after the page's second confirmation.
        if draft.duplicate is not None:
            raise AgentActionError("unresolved duplicate")
        for name in P0_REQUIRED:
            value = draft.fields[name].value
            if value is None or (isinstance(value, str) and value.strip() == ""):
                raise AgentActionError(f"missing {name}")
        submit = submit_to_mock_psa_fn or submit_to_mock_psa
        result = submit(draft)
        ok = isinstance(result, dict) and result.get("ok")
        label = "Create new anyway" if requested == "create_new" else "Confirm submit"
        _remember_human(draft, requested, f"{label}: {'ticket written' if ok else 'not written'}")
        return result

    if action == "attach":
        if draft.duplicate is None or not draft.duplicate.target_ticket_id:
            raise AgentActionError("no duplicate target")
        # A pending draft has no PSA ticket. Attaching would invent one.
        if getattr(draft.duplicate, "target_kind", "ticket") == "pending_draft":
            raise AgentActionError("pending draft is not a ticket")
        if attach_to_existing is None:
            raise AgentActionError("no duplicate target")
        result = attach_to_existing(draft.duplicate.target_ticket_id, draft)
        draft.status = "attached"
        draft.psa_ticket_id = draft.duplicate.target_ticket_id
        _remember_human(draft, "attach", f"Attached to {draft.psa_ticket_id}")
        return result

    if action == "reject":
        draft.status = "rejected"
        _remember_human(draft, "reject", "Rejected. No ticket was created.")
        return draft

    if action == "ignore":
        draft.status = "rejected"
        if "ignored" not in draft.flags:
            draft.flags.append("ignored")
        _remember_human(draft, "ignore", "Ignored. No ticket was created.")
        return draft

    raise AgentActionError(f"unsupported action {action}")


# ---------------------------------------------------------------------------
# 4.10
# ---------------------------------------------------------------------------
class _EphemeralPSA:
    def __init__(self) -> None:
        self._n = 2000

    def create(self, payload: dict[str, Any]):
        self._n += 1
        return SimpleNamespace(id=f"PSA-{self._n}")


def submit_to_mock_psa(
    draft: DraftTicket,
    *,
    mock_psa: Optional[Any] = None,
    notify_customer_created: Optional[Callable[[DraftTicket], None]] = None,
    notify_staff_created: Optional[Callable[[DraftTicket], None]] = None,
    notify_staff_pending: Optional[Callable[[DraftTicket], None]] = None,
) -> dict[str, Any]:
    """Map P0 fields onto the mock PSA. Ticket created is sent only after success."""
    psa = mock_psa if mock_psa is not None else _EphemeralPSA()
    defaults = draft.msp_defaults or {}
    payload = {
        "summary": draft.fields["summary"].value,
        "description": draft.fields["description"].value,
        "company": draft.fields["company"].value,
        "priority": draft.fields["priority"].value,
        "category": draft.fields["category"].value,
        "source": draft.fields["source"].value,
        "board": defaults.get("board", "Service Desk"),
        "status": "New",
        "contact": draft.fields["contact"].value,
        "device": draft.fields["device"].value,
        "impact": draft.fields["impact"].value,
    }
    try:
        ticket = psa.create(payload)
    except Exception as err:  # noqa: BLE001 - PSA failure is a demo branch
        draft.route = "pending_review"
        draft.status = "pending_review"
        draft.psa_error = str(err)
        if "psa_failed" not in draft.flags:
            draft.flags.append("psa_failed")
        if notify_staff_pending is not None:
            notify_staff_pending(draft)
        record_step(
            step="PSA write",
            outcome=f"Write failed: {err}",
            source="rule",
            data_read=["ticket system create", "original text kept"],
        )
        return {"ok": False, "draft": draft}

    draft.status = "submitted"
    draft.psa_ticket_id = ticket.id
    if notify_customer_created is not None:
        notify_customer_created(draft)
    if notify_staff_created is not None:
        notify_staff_created(draft)
    record_step(
        step="PSA write",
        outcome=f"Ticket {ticket.id} created",
        source="rule",
        data_read=[
            f"id={ticket.id}",
            f"board={payload['board']}",
            f"status={payload['status']}",
            f"category={payload['category']}",
        ],
    )
    return {"ok": True, "ticket": ticket}


# ---------------------------------------------------------------------------
# 3.1
# ---------------------------------------------------------------------------
def _dep(deps: dict[str, Any], name: str, fallback: Any) -> Any:
    if name in deps and deps[name] is not None:
        return deps[name]
    return fallback


def _remember_human(draft: DraftTicket, action: str, outcome: str) -> None:
    draft.trace.append(
        {
            "order": len(draft.trace) + 1,
            "step": "Human action",
            "outcome": outcome,
            "confidence": None,
            "source": "human",
            "tool": None,
            "tool_input": {"action": action},
            "data_read": [f"field edits recorded: {len(draft.audit)}"],
            "model": None,
            "latency_ms": None,
            "detail": action,
            "at": datetime.now(timezone.utc).isoformat(),
        }
    )


def run_intake_pipeline(
    input_data: dict[str, Any],
    *,
    customer_db: Optional[list[CustomerRecord]] = None,
    open_tickets: Optional[list[MockExistingTicket]] = None,
    pending_drafts: Optional[list[DraftTicket]] = None,
    rules: Optional[GateRules] = None,
    deps: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Run preprocessing through the gate, then mock PSA or the pending queue."""
    from intake.demo_data import default_customer_db, default_open_tickets, default_rules

    deps = dict(deps or {})
    if customer_db is None:
        customer_db = default_customer_db()
    if open_tickets is None:
        open_tickets = default_open_tickets()
    if rules is None:
        rules = default_rules()

    provider = deps.get("provider") or _provider()
    token = None
    if active_trace() is None:
        _, token = begin_trace()
    set_tool_runtime(customer_db=customer_db, open_tickets=open_tickets, rules=rules)
    try:
        return _run_intake_body(
            input_data,
            customer_db=customer_db,
            open_tickets=open_tickets,
            pending_drafts=pending_drafts,
            rules=rules,
            deps=deps,
            provider=provider,
        )
    finally:
        if token is not None:
            end_trace(token)


def _run_intake_body(
    input_data, *, customer_db, open_tickets, rules, deps, provider, pending_drafts=None
):
    event = receive_and_preprocess(
        input_data,
        now_fn=_dep(deps, "now_fn", None),
        send_customer_ack=_dep(deps, "send_customer_ack", None),
        enqueue=_dep(deps, "enqueue", None),
        gen_id=_dep(deps, "gen_id", None),
    )
    relation = is_ticket_related(
        event,
        relevance_model=_dep(deps, "relevance_model", provider.relevance),
        top_keywords=_dep(deps, "top_keywords", provider.top_keywords),
        log_invalid_path=_dep(deps, "log_invalid_path", None),
    )
    if not relation["related"]:
        _call_log(
            deps.get("log_invalid_path"),
            event,
            reason="not_ticket_related",
            score=relation["score"],
            evidence=relation["evidence"],
        )
        return {"status": "invalid", "reason": "not_ticket_related"}

    draft = structure_ticket(
        event,
        extract_field=_dep(deps, "extract_field", provider.extract_field),
        min_nonzero_confidence=_dep(deps, "min_nonzero_confidence", None),
    )
    if rules.defaults:
        draft.msp_defaults = dict(rules.defaults)

    customer = validate_customer(
        event,
        draft,
        customer_db,
        log_invalid_path=_dep(deps, "log_invalid_path", None),
    )
    if not customer["valid"]:
        _call_log(deps.get("log_invalid_path"), event, reason="not_msp_customer")
        draft.status = "invalid"
        attach_trace(draft)
        return {"status": "invalid", "reason": "not_msp_customer"}

    duplicate = check_duplicate(
        draft,
        open_tickets,
        similarity=_dep(deps, "similarity", provider.similarity),
        same_source=_dep(deps, "same_source", provider.same_source),
        detect_new_info=_dep(deps, "detect_new_info", provider.detect_new_info),
        pending_drafts=pending_drafts,
    )
    if duplicate["is_duplicate"]:
        draft.flags.append("duplicate_candidate")

    draft = analyze_completeness(
        draft,
        event,
        render_clarification_template=_dep(
            deps, "render_clarification_template", provider.render_clarification
        ),
    )
    if not draft.complete and "incomplete" not in draft.flags:
        draft.flags.append("incomplete")

    draft = suggest_classification(
        draft,
        event,
        classify_category=_dep(deps, "classify_category", provider.classify_category),
        classify_priority=_dep(deps, "classify_priority", provider.classify_priority),
    )
    draft = evaluate_gate(
        draft,
        rules,
        notify_staff_pending=_dep(deps, "notify_staff_pending", None),
    )

    if draft.route == "auto_submit":
        result = submit_to_mock_psa(
            draft,
            mock_psa=_dep(deps, "mock_psa", None),
            notify_customer_created=_dep(deps, "notify_customer_created", None),
            notify_staff_created=_dep(deps, "notify_staff_created", None),
            notify_staff_pending=_dep(deps, "notify_staff_pending", None),
        )
        if result["ok"]:
            attach_trace(draft)
            return {"status": "submitted", "ticket": result["ticket"], "draft": draft}
        draft.route = "pending_review"
        draft.status = "pending_review"
        record_step(
            step="Pending review",
            outcome="Ticket system write failed",
            source="rule",
            data_read=[draft.psa_error or "psa_failed"],
        )
        attach_trace(draft)
        return {"status": "pending_review", "reason": "psa_failed", "draft": draft}

    draft.status = "pending_review"
    record_step(
        step="Pending review",
        outcome="Waiting for a specialist",
        source="rule",
        data_read=list(draft.route_reason or draft.gate_failures or []),
    )
    attach_trace(draft)
    return {"status": "pending_review", "draft": draft}
