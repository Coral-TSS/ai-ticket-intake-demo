"""TC-3.1-* run_intake_pipeline branches (spec section 3.1)."""

from __future__ import annotations

from typing import Any

import pytest

from intake.models import (
    DraftTicket,
    DuplicateSuggestion,
    FieldSuggestion,
    IntakeEvent,
)
from intake.pipeline import run_intake_pipeline


def _fs(v, c=0.9, e=None):
    return FieldSuggestion(v, c, list(e or ["e"]))


def _base_deps(
    *,
    related=True,
    rel_score=0.9,
    valid_customer=True,
    is_dup=False,
    dup_suggestion=None,
    complete=True,
    overall=0.86,
    category="Email / M365",
    cat_conf=0.91,
    route="auto_submit",
    psa_ok=True,
    fields=None,
):
    """Inject each step so the test does not depend on a live model."""
    calls = {"ack": 0, "created": 0, "pending": 0, "enqueue_pending": 0}

    def receive(input_data, **kw):
        calls["ack"] += 1
        return IntakeEvent(
            event_id="evt_p",
            msp_id="acme",
            source=input_data.get("channel", "portal"),
            received_at=__import__("datetime").datetime.now(
                __import__("datetime").timezone.utc
            ),
            raw_subject=input_data.get("subject", ""),
            raw_body=input_data.get("body", ""),
            ack_sent=True,
            from_email=(input_data.get("from") or "").lower() or None,
            portal_user=None,
        )

    # Pipeline under test should call real functions; these tests assert
    # end behavior once implemented. For RED they just call run_intake_pipeline.
    return calls


def test_unrelated_stops_as_invalid(scenario_a_input, customer_db, open_tickets, acme_gate_rules):
    result = run_intake_pipeline(
        scenario_a_input,
        customer_db=customer_db,
        open_tickets=open_tickets,
        rules=acme_gate_rules,
        deps={
            "relevance_model": lambda t: 0.2,
            "extract_field": lambda s, b, n: _fs(None, 0.0, []),
        },
    )
    assert result["status"] == "invalid"
    assert result["reason"] == "not_ticket_related"


def test_non_msp_customer_stops_as_invalid(
    scenario_b_input, customer_db, open_tickets, acme_gate_rules
):
    payload = {**scenario_b_input, "from": "outsider@not-a-client.example"}
    result = run_intake_pipeline(
        payload,
        customer_db=customer_db,
        open_tickets=open_tickets,
        rules=acme_gate_rules,
        deps={
            "relevance_model": lambda t: 0.9,
            "extract_field": lambda s, b, n: _fs("x", 0.9, ["e"])
            if n != "source"
            else _fs("email", 1.0, ["channel=email"]),
        },
    )
    assert result["status"] == "invalid"
    assert result["reason"] == "not_msp_customer"


def test_duplicate_flags_and_continues_to_pending(
    scenario_c_input, customer_db, open_tickets, acme_gate_rules, scenario_a_fields
):
    """A duplicate is flagged and the pipeline continues to pending review."""

    def extract(s, b, n):
        # rough fields for VPN follow-up
        mapping = {
            "summary": _fs("VPN follow-up Finance cannot connect", 0.88, ["VPN"]),
            "description": _fs(b, 0.88, ["body"]),
            "company": _fs("Contoso Retail", 0.9, ["domain"]),
            "priority": _fs("High", 0.85, ["two hours"]),
            "category": _fs("Network / VPN", 0.9, ["VPN"]),
            "contact": _fs("Jane Chen", 0.9, ["email"]),
            "device": _fs(None, 0.0, []),
            "impact": _fs("Finance team", 0.85, ["Finance"]),
        }
        return mapping.get(n, _fs(None, 0.0, []))

    result = run_intake_pipeline(
        scenario_c_input,
        customer_db=customer_db,
        open_tickets=open_tickets,
        rules=acme_gate_rules,
        deps={
            "relevance_model": lambda t: 0.95,
            "extract_field": extract,
            "similarity": lambda *a: 0.91,
            "same_source": lambda d, t: True,
            "detect_new_info": lambda d, t: True,
            "classify_category": lambda *a, **k: _fs("Network / VPN", 0.9, ["VPN"]),
            "classify_priority": lambda *a, **k: _fs("High", 0.85, ["hours"]),
        },
    )
    assert result["status"] == "pending_review"
    draft = result.get("draft")
    assert draft is not None
    assert "duplicate_candidate" in draft.flags
    assert draft.duplicate is not None
    assert draft.duplicate.action == "attach"


def test_incomplete_flags_and_pending(
    scenario_b_input, customer_db, open_tickets, acme_gate_rules, scenario_b_fields
):
    def extract(s, b, n):
        f = scenario_b_fields.get(n)
        return f if f else _fs(None, 0.0, [])

    result = run_intake_pipeline(
        scenario_b_input,
        customer_db=customer_db,
        open_tickets=open_tickets,
        rules=acme_gate_rules,
        deps={
            "relevance_model": lambda t: 0.8,
            "extract_field": extract,
            "similarity": lambda *a: 0.1,
            "classify_category": lambda *a, **k: scenario_b_fields["category"],
            "classify_priority": lambda *a, **k: scenario_b_fields["priority"],
            "render_clarification_template": lambda **k: "clarify please",
        },
    )
    assert result["status"] == "pending_review"
    draft = result["draft"]
    assert "incomplete" in draft.flags
    assert draft.complete is False


def test_auto_submit_success(
    scenario_a_input, customer_db, open_tickets, acme_gate_rules, scenario_a_fields
):
    class PSA:
        def create(self, payload):
            return type("T", (), {"id": "PSA-2001"})()

    notifications = []

    def extract(s, b, n):
        return scenario_a_fields[n]

    result = run_intake_pipeline(
        scenario_a_input,
        customer_db=customer_db,
        open_tickets=open_tickets,
        rules=acme_gate_rules,
        deps={
            "relevance_model": lambda t: 0.95,
            "extract_field": extract,
            "similarity": lambda *a: 0.2,
            "classify_category": lambda *a, **k: scenario_a_fields["category"],
            "classify_priority": lambda *a, **k: scenario_a_fields["priority"],
            "mock_psa": PSA(),
            "notify_customer_created": lambda d: notifications.append("created"),
            "send_customer_ack": lambda e: notifications.append("ack"),
        },
    )
    assert result["status"] == "submitted"
    assert result["ticket"].id == "PSA-2001"
    # Acknowledgement is recorded before the created notification.
    assert notifications.index("ack") < notifications.index("created")


def test_psa_failure_becomes_pending(
    scenario_a_input, customer_db, open_tickets, acme_gate_rules, scenario_a_fields
):
    class PSA:
        def create(self, payload):
            raise RuntimeError("boom")

    def extract(s, b, n):
        return scenario_a_fields[n]

    result = run_intake_pipeline(
        scenario_a_input,
        customer_db=customer_db,
        open_tickets=open_tickets,
        rules=acme_gate_rules,
        deps={
            "relevance_model": lambda t: 0.95,
            "extract_field": extract,
            "similarity": lambda *a: 0.2,
            "classify_category": lambda *a, **k: scenario_a_fields["category"],
            "classify_priority": lambda *a, **k: scenario_a_fields["priority"],
            "mock_psa": PSA(),
        },
    )
    assert result["status"] == "pending_review"
    assert result.get("reason") == "psa_failed"


def test_security_incident_never_auto(
    scenario_a_input, customer_db, open_tickets, acme_gate_rules, scenario_a_fields
):
    fields = dict(scenario_a_fields)
    fields["category"] = _fs("Security Incident", 0.95, ["malware"])

    def extract(s, b, n):
        return fields[n]

    result = run_intake_pipeline(
        scenario_a_input,
        customer_db=customer_db,
        open_tickets=open_tickets,
        rules=acme_gate_rules,
        deps={
            "relevance_model": lambda t: 0.95,
            "extract_field": extract,
            "similarity": lambda *a: 0.1,
            "classify_category": lambda *a, **k: fields["category"],
            "classify_priority": lambda *a, **k: fields["priority"],
        },
    )
    assert result["status"] == "pending_review"
    assert "created" not in str(result).lower() or result["status"] != "submitted"


def test_duplicate_no_new_info_suggests_ignore_pending(
    scenario_c_input, customer_db, open_tickets, acme_gate_rules
):
    def extract(s, b, n):
        mapping = {
            "summary": _fs("VPN drops", 0.88, ["VPN"]),
            "description": _fs(b, 0.88, ["body"]),
            "company": _fs("Contoso Retail", 0.9, ["d"]),
            "priority": _fs("High", 0.85, ["e"]),
            "category": _fs("Network / VPN", 0.9, ["VPN"]),
            "contact": _fs("Jane Chen", 0.9, ["e"]),
            "device": _fs(None, 0.0, []),
            "impact": _fs(None, 0.0, []),
        }
        return mapping.get(n, _fs(None, 0.0, []))

    result = run_intake_pipeline(
        scenario_c_input,
        customer_db=customer_db,
        open_tickets=open_tickets,
        rules=acme_gate_rules,
        deps={
            "relevance_model": lambda t: 0.95,
            "extract_field": extract,
            "similarity": lambda *a: 0.91,
            "same_source": lambda d, t: True,
            "detect_new_info": lambda d, t: False,
            "classify_category": lambda *a, **k: _fs("Network / VPN", 0.9, ["e"]),
            "classify_priority": lambda *a, **k: _fs("High", 0.85, ["e"]),
        },
    )
    assert result["status"] == "pending_review"
    assert result["draft"].duplicate.action == "ignore"
