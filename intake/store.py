"""In-memory mock PSA and draft queue, with an optional JSON snapshot."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from intake.demo_data import COMPANY_IDS, default_open_tickets
from intake.models import DraftTicket, DuplicateSuggestion, FieldSuggestion, MockExistingTicket


def _seed_ticket() -> dict[str, Any]:
    return {
        "id": "TKT-1042",
        "summary": "VPN drops every few minutes",
        "description": "Finance VPN instability since morning",
        "company": "Contoso Retail",
        "priority": "High",
        "category": "Network / VPN",
        "source": "portal",
        "board": "Service Desk",
        "status": "In Progress",
        "contact": "Jane Chen",
        "device": None,
        "impact": None,
        "path_label": "Existing ticket",
    }


class MockPSA:
    """Local stand-in for a PSA. The first created ticket is PSA-2001."""

    def __init__(self) -> None:
        self.tickets: dict[str, dict[str, Any]] = {"TKT-1042": _seed_ticket()}
        self.notes: dict[str, list[dict[str, Any]]] = {}
        self.next_number = 2001
        self.next_path = "Automatic"

    def create(self, payload: dict[str, Any]):
        ticket_id = f"PSA-{self.next_number}"
        self.next_number += 1
        record = dict(payload)
        record["id"] = ticket_id
        record["path_label"] = self.next_path or "Automatic"
        self.tickets[ticket_id] = record
        self.next_path = "Automatic"
        return SimpleNamespace(id=ticket_id)

    def add_note(self, ticket_id: str, draft: DraftTicket) -> dict[str, Any]:
        summary = draft.fields["summary"].value or ""
        body = draft.fields["description"].value or ""
        note = {
            "id": f"note-{len(self.notes.get(ticket_id, [])) + 1}",
            "at": datetime.now().astimezone().strftime("%Y-%m-%d %H:%M UTC"),
            "summary": summary,
            "body": body,
            "draft_id": draft.draft_id,
        }
        self.notes.setdefault(ticket_id, []).append(note)
        if ticket_id not in self.tickets:
            self.tickets[ticket_id] = {
                "id": ticket_id,
                "summary": "(missing ticket)",
                "description": "",
                "path_label": "Existing ticket",
                "board": "Service Desk",
                "status": "In Progress",
            }
        return note


class Store:
    def __init__(self, persist_path: str | None = None, psa: MockPSA | None = None):
        self.persist_path = persist_path
        self.psa = psa or MockPSA()
        self.drafts: dict[str, DraftTicket] = {}
        self.customer_events: list[tuple[str, str]] = []
        self.traces: dict[str, list] = {}
        if persist_path:
            self.load()

    def note_ack(self, event) -> None:
        self.customer_events.append(("ack", event.event_id))

    def note_created(self, draft: DraftTicket) -> None:
        self.customer_events.append(("created", draft.draft_id))

    def save_trace(self, steps: list) -> str:
        trace_id = f"trace_{len(self.traces) + 1:04d}"
        self.traces[trace_id] = steps
        self.save()
        return trace_id

    def save_draft(self, draft: DraftTicket) -> None:
        self.drafts[draft.draft_id] = draft
        self.save()

    def open_tickets(self) -> list[MockExistingTicket]:
        """Open PSA tickets only. Pending drafts are listed by pending_drafts()."""
        tickets = default_open_tickets()
        for ticket_id, record in self.psa.tickets.items():
            if ticket_id == "TKT-1042":
                continue
            if record.get("status") not in ("New", "In Progress", None):
                continue
            company_id = COMPANY_IDS.get(record.get("company") or "", "")
            if not company_id:
                continue
            tickets.append(
                MockExistingTicket(
                    id=ticket_id,
                    company_id=company_id,
                    summary=record.get("summary") or "",
                    description=record.get("description") or "",
                    category=record.get("category") or "Other",
                    priority=record.get("priority") or "Medium",
                    status=record.get("status") or "New",
                    source=record.get("source") or "portal",
                    contact_email="",
                )
            )
        return tickets

    def pending_drafts(self) -> list[DraftTicket]:
        """Intakes still waiting for review, oldest first.

        Duplicate checking compares a new intake with these drafts. A draft
        that was submitted is already represented by its PSA ticket.
        """
        waiting = [draft for draft in self.drafts.values() if draft.status == "pending_review"]

        def _when(draft: DraftTicket) -> str:
            received = getattr(draft, "received_at", None)
            if isinstance(received, datetime):
                return received.isoformat()
            return ""

        waiting.sort(key=_when)
        return waiting

    def save(self) -> None:
        if not self.persist_path:
            return
        path = Path(self.persist_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "next_number": self.psa.next_number,
            "tickets": self.psa.tickets,
            "notes": self.psa.notes,
            "drafts": [draft_to_dict(draft) for draft in self.drafts.values()],
            "customer_events": self.customer_events,
            "traces": self.traces,
        }
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def load(self) -> None:
        path = Path(self.persist_path or "")
        if not path.exists():
            return
        data = json.loads(path.read_text(encoding="utf-8"))
        self.psa.next_number = int(data.get("next_number") or 2001)
        self.psa.tickets = data.get("tickets") or {"TKT-1042": _seed_ticket()}
        self.psa.notes = data.get("notes") or {}
        self.customer_events = [tuple(item) for item in data.get("customer_events") or []]
        self.traces = data.get("traces") or {}
        self.drafts = {}
        for raw in data.get("drafts") or []:
            draft = draft_from_dict(raw)
            self.drafts[draft.draft_id] = draft


def draft_to_dict(draft: DraftTicket) -> dict[str, Any]:
    data = asdict(draft)
    received = getattr(draft, "received_at", None)
    data["_meta"] = {
        "source_subject": getattr(draft, "source_subject", None),
        "source_body": getattr(draft, "source_body", None),
        "source_from": getattr(draft, "source_from", None),
        "source_channel": getattr(draft, "source_channel", None),
        "received_at": received.isoformat() if isinstance(received, datetime) else None,
        "portal_user_name": getattr(draft, "portal_user_name", None),
        "portal_user_email": getattr(draft, "portal_user_email", None),
        "ai_note": getattr(draft, "ai_note", None),
        "intake_path": getattr(draft, "intake_path", None),
    }
    return data


def draft_from_dict(data: dict[str, Any]) -> DraftTicket:
    raw = dict(data)
    meta = raw.pop("_meta", {}) or {}
    fields = {
        name: FieldSuggestion(
            value=field.get("value"),
            confidence=float(field.get("confidence") or 0),
            evidence=list(field.get("evidence") or []),
        )
        for name, field in (raw.get("fields") or {}).items()
    }
    duplicate = raw.get("duplicate")
    draft = DraftTicket(
        draft_id=raw["draft_id"],
        event_id=raw["event_id"],
        msp_id=raw.get("msp_id") or "acme",
        fields=fields,
        overall_confidence=float(raw.get("overall_confidence") or 0),
        complete=bool(raw.get("complete")),
        missing_fields=list(raw.get("missing_fields") or []),
        ambiguous_fields=list(raw.get("ambiguous_fields") or []),
        clarification_draft=raw.get("clarification_draft"),
        duplicate=DuplicateSuggestion(**duplicate) if duplicate else None,
        flags=list(raw.get("flags") or []),
        route=raw.get("route"),
        route_reason=raw.get("route_reason"),
        gate_failures=raw.get("gate_failures"),
        psa_ticket_id=raw.get("psa_ticket_id"),
        psa_error=raw.get("psa_error"),
        company_id=raw.get("company_id"),
        status=raw.get("status") or "analyzing",
        requires_human=bool(raw.get("requires_human")),
        audit=list(raw.get("audit") or []),
        trace=list(raw.get("trace") or []),
        citations=list(raw.get("citations") or []),
        msp_defaults=dict(raw.get("msp_defaults") or {"board": "Service Desk", "status": "New"}),
    )
    draft.source_subject = meta.get("source_subject")
    draft.source_body = meta.get("source_body")
    draft.source_from = meta.get("source_from")
    draft.source_channel = meta.get("source_channel")
    if meta.get("received_at"):
        draft.received_at = datetime.fromisoformat(meta["received_at"])
    draft.portal_user_name = meta.get("portal_user_name")
    draft.portal_user_email = meta.get("portal_user_email")
    draft.ai_note = meta.get("ai_note")
    draft.intake_path = meta.get("intake_path")
    return draft
