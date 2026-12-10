"""TC-4.4-* validate_customer（spec §4.4）"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from intake.models import DraftTicket, FieldSuggestion, IntakeEvent, PortalUser
from intake.pipeline import validate_customer


def _empty_draft() -> DraftTicket:
    fields = {
        k: FieldSuggestion(None, 0.0, [])
        for k in [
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
    }
    return DraftTicket(
        draft_id="d1", event_id="e1", msp_id="acme", fields=fields
    )


def test_match_by_portal_company_id(portal_event, customer_db):
    draft = _empty_draft()
    result = validate_customer(portal_event, draft, customer_db)
    assert result["valid"] is True
    assert result["company_id"] == "co_contoso"
    assert draft.fields["company"].value == "Contoso Retail"
    assert draft.company_id == "co_contoso"
    assert draft.fields["company"].confidence >= 0.9


def test_match_by_email_domain(customer_db):
    event = IntakeEvent(
        event_id="e",
        msp_id="acme",
        source="email",
        received_at=datetime.now(timezone.utc),
        raw_subject="s",
        raw_body="b",
        ack_sent=True,
        from_email="alex@contoso.com",
    )
    draft = _empty_draft()
    result = validate_customer(event, draft, customer_db)
    assert result["valid"] is True
    assert draft.fields["company"].value == "Contoso Retail"


def test_match_by_contact_email_fills_contact_when_empty(customer_db):
    event = IntakeEvent(
        event_id="e",
        msp_id="acme",
        source="email",
        received_at=datetime.now(timezone.utc),
        raw_subject="s",
        raw_body="b",
        ack_sent=True,
        from_email="jane.chen@contoso.com",
    )
    draft = _empty_draft()
    result = validate_customer(event, draft, customer_db)
    assert result["valid"] is True
    assert draft.fields["contact"].value == "Jane Chen"


def test_first_non_null_candidate_wins(portal_event, customer_db):
    """The portal company id wins over a later domain match."""
    draft = _empty_draft()
    result = validate_customer(portal_event, draft, customer_db)
    assert result["company_id"] == "co_contoso"


def test_directory_contact_fill_does_not_change_confidence(customer_db):
    """Spec section 4.4 sets the contact name only, not its confidence."""
    event = IntakeEvent(
        event_id="e",
        msp_id="acme",
        source="email",
        received_at=datetime.now(timezone.utc),
        raw_subject="s",
        raw_body="b",
        ack_sent=True,
        from_email="jane.chen@contoso.com",
    )
    draft = _empty_draft()
    validate_customer(event, draft, customer_db)
    assert draft.fields["contact"].value == "Jane Chen"
    assert draft.fields["contact"].confidence == 0.0


def test_extracted_company_confidence_is_kept(customer_db):
    """Scenario B's domain match is 0.86. The directory fill must not raise it."""
    event = IntakeEvent(
        event_id="e",
        msp_id="acme",
        source="email",
        received_at=datetime.now(timezone.utc),
        raw_subject="printer",
        raw_body="body",
        ack_sent=True,
        from_email="alex@contoso.com",
    )
    draft = _empty_draft()
    draft.fields["company"].confidence = 0.86
    draft.fields["company"].evidence = ["domain=contoso.com"]
    validate_customer(event, draft, customer_db)
    assert draft.fields["company"].value == "Contoso Retail"
    assert draft.fields["company"].confidence == 0.86


def test_no_match_returns_invalid_and_logs(customer_db):
    logs = []
    event = IntakeEvent(
        event_id="e",
        msp_id="acme",
        source="email",
        received_at=datetime.now(timezone.utc),
        raw_subject="hi",
        raw_body="body",
        ack_sent=True,
        from_email="stranger@unknown.example",
    )
    draft = _empty_draft()
    result = validate_customer(
        event,
        draft,
        customer_db,
        log_invalid_path=lambda *a, **k: logs.append(True),
    )
    assert result["valid"] is False
    assert logs
