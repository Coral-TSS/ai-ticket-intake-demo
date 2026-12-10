"""Data structures and constants for the intake demo (spec sections 4 and 5)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Optional

TARGET_FIELDS = [
    "summary",
    "description",
    "company",
    "priority",
    "category",
    "source",
    "contact",
    "device",
    "impact",
]

P0_REQUIRED = ["summary", "description", "company", "priority", "category", "source"]

AMBIGUOUS_MARKERS = ["something", "broken", "issue", "help", "asap", "问题", "坏了"]

CATEGORIES = [
    "Network / VPN",
    "Hardware / Printer",
    "Hardware / PC",
    "Software / Application",
    "Email / M365",
    "Security Incident",
    "Other",
]

PRIORITIES = ["Low", "Medium", "High", "Critical"]

SourceChannel = Literal["portal", "email"]
DraftStatus = Literal[
    "analyzing", "pending_review", "submitted", "attached", "rejected", "invalid"
]
Route = Literal["auto_submit", "pending_review"]
DupType = Literal["same_source_followup", "multi_source"]
DupAction = Literal["attach", "ignore", "create_new"]
AgentAction = Literal["submit", "attach", "reject", "ignore", "create_new"]


@dataclass
class PortalUser:
    name: str
    email: str
    company_id: str


@dataclass
class IntakeEvent:
    event_id: str
    msp_id: str
    source: SourceChannel
    received_at: datetime
    raw_subject: str
    raw_body: str
    ack_sent: bool
    from_email: Optional[str] = None
    portal_user: Optional[PortalUser] = None


@dataclass
class FieldSuggestion:
    value: Optional[str]
    confidence: float
    evidence: list[str] = field(default_factory=list)


@dataclass
class DuplicateSuggestion:
    action: DupAction
    target_ticket_id: str
    similarity: float
    dup_type: DupType
    has_new_info: bool
    # "ticket" is an open PSA ticket. "pending_draft" is an earlier intake that
    # is still waiting for review. target_ticket_id then holds that draft id.
    target_kind: Literal["ticket", "pending_draft"] = "ticket"
    target_summary: str = ""


@dataclass
class AuditEntry:
    field: str
    frm: Any  # "from" is reserved
    to: Any


@dataclass
class DraftTicket:
    draft_id: str
    event_id: str
    msp_id: str
    fields: dict[str, FieldSuggestion]
    overall_confidence: float = 0.0
    complete: bool = False
    missing_fields: list[str] = field(default_factory=list)
    ambiguous_fields: list[str] = field(default_factory=list)
    clarification_draft: Optional[str] = None
    duplicate: Optional[DuplicateSuggestion] = None
    flags: list[str] = field(default_factory=list)
    route: Optional[Route] = None
    route_reason: Optional[list[str]] = None
    gate_failures: Optional[list[str]] = None
    psa_ticket_id: Optional[str] = None
    psa_error: Optional[str] = None
    company_id: Optional[str] = None
    status: DraftStatus = "analyzing"
    requires_human: bool = False
    audit: list[dict[str, Any]] = field(default_factory=list)
    trace: list[dict[str, Any]] = field(default_factory=list)
    citations: list[dict[str, Any]] = field(default_factory=list)
    msp_defaults: dict[str, str] = field(
        default_factory=lambda: {"board": "Service Desk", "status": "New"}
    )


@dataclass
class GateRule:
    id: str
    type: str
    value: Any


@dataclass
class GateRules:
    msp_id: str
    gates: list[GateRule]
    defaults: dict[str, str] = field(
        default_factory=lambda: {"board": "Service Desk", "status": "New"}
    )


@dataclass
class MockExistingTicket:
    id: str
    company_id: str
    summary: str
    description: str
    category: str
    priority: str
    status: str
    source: str
    contact_email: str


@dataclass
class CustomerRecord:
    company_id: str
    company_name: str
    domains: list[str]
    contact_emails: dict[str, str]  # email -> contact_name
