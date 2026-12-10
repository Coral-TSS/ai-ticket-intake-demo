"""
End-to-end scenarios. AI output is injected so the runs stay repeatable.
"""

from __future__ import annotations

from intake.models import FieldSuggestion
from intake.pipeline import apply_agent_action, run_intake_pipeline


def _extract_from(fields):
    def extract(s, b, n):
        return fields[n]

    return extract


class PSAOk:
    def __init__(self):
        self.payloads = []

    def create(self, payload):
        self.payloads.append(payload)
        return type("T", (), {"id": "PSA-2001"})()


def test_e2e_scenario_a_happy_path_auto_submit(
    scenario_a_input, customer_db, open_tickets, acme_gate_rules, scenario_a_fields
):
    notes = []
    psa = PSAOk()
    result = run_intake_pipeline(
        scenario_a_input,
        customer_db=customer_db,
        open_tickets=open_tickets,
        rules=acme_gate_rules,
        deps={
            "relevance_model": lambda t: 0.95,
            "extract_field": _extract_from(scenario_a_fields),
            "similarity": lambda *a: 0.25,  # below the duplicate threshold versus TKT-1042
            "classify_category": lambda *a, **k: scenario_a_fields["category"],
            "classify_priority": lambda *a, **k: scenario_a_fields["priority"],
            "mock_psa": psa,
            "send_customer_ack": lambda e: notes.append("ack"),
            "notify_customer_created": lambda d: notes.append("created"),
            "notify_staff_created": lambda d: notes.append("staff_created"),
        },
    )
    assert result["status"] == "submitted"
    assert result["ticket"].id == "PSA-2001"
    assert psa.payloads[0]["board"] == "Service Desk"
    assert psa.payloads[0]["status"] == "New"
    assert psa.payloads[0]["category"] == "Email / M365"
    assert notes[0] == "ack"
    assert "created" in notes
    # overall 0.86
    # Success is the submitted ticket and the mapped fields.


def test_e2e_scenario_b_incomplete_then_agent_edits_and_submit(
    scenario_b_input, customer_db, open_tickets, acme_gate_rules, scenario_b_fields
):
    result = run_intake_pipeline(
        scenario_b_input,
        customer_db=customer_db,
        open_tickets=open_tickets,
        rules=acme_gate_rules,
        deps={
            "relevance_model": lambda t: 0.85,
            "extract_field": _extract_from(scenario_b_fields),
            "similarity": lambda *a: 0.1,
            "classify_category": lambda *a, **k: scenario_b_fields["category"],
            "classify_priority": lambda *a, **k: scenario_b_fields["priority"],
            "render_clarification_template": lambda **k: (
                "Hi Alex,\nThanks for reporting the printer issue."
            ),
        },
    )
    assert result["status"] == "pending_review"
    draft = result["draft"]
    assert draft.complete is False
    assert draft.clarification_draft
    assert "unclear_issue_or_category" in draft.flags or draft.fields["category"].confidence < 0.60
    assert draft.fields["device"].value is None  # not invented

    psa = PSAOk()
    # Reviewer changes category and fills device.
    # Scenario B already has the other required values.
    # Submit checks that each required value is present.
    out = apply_agent_action(
        draft,
        "submit",
        {"category": "Hardware / Printer", "device": "3F-HP-402"},
        submit_to_mock_psa_fn=lambda d: __import__(
            "intake.pipeline", fromlist=["submit_to_mock_psa"]
        ).submit_to_mock_psa(
            d,
            mock_psa=psa,
            notify_customer_created=lambda x: None,
            notify_staff_created=lambda x: None,
        ),
    )
    assert draft.fields["category"].value == "Hardware / Printer"
    assert draft.fields["device"].value == "3F-HP-402"
    assert "agent_edit" in draft.fields["device"].evidence
    assert psa.payloads and psa.payloads[0]["category"] == "Hardware / Printer"
    assert psa.payloads[0]["device"] == "3F-HP-402"


def test_e2e_scenario_c_duplicate_attach(
    scenario_c_input, customer_db, open_tickets, acme_gate_rules
):
    def extract(s, b, n):
        m = {
            "summary": FieldSuggestion(
                "VPN drops — Finance cannot connect", 0.88, ["VPN", "Finance"]
            ),
            "description": FieldSuggestion(b, 0.88, ["body"]),
            "company": FieldSuggestion("Contoso Retail", 0.9, ["domain"]),
            "priority": FieldSuggestion("High", 0.85, ["two hours"]),
            "category": FieldSuggestion("Network / VPN", 0.9, ["VPN"]),
            "contact": FieldSuggestion("Jane Chen", 0.95, ["from"]),
            "device": FieldSuggestion(None, 0.0, []),
            "impact": FieldSuggestion("whole Finance team", 0.85, ["Finance"]),
            "source": FieldSuggestion("email", 1.0, ["channel=email"]),
        }
        return m[n]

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
            "classify_category": lambda *a, **k: FieldSuggestion(
                "Network / VPN", 0.9, ["VPN"]
            ),
            "classify_priority": lambda *a, **k: FieldSuggestion("High", 0.85, ["hours"]),
        },
    )
    assert result["status"] == "pending_review"
    draft = result["draft"]
    assert draft.duplicate.similarity == 0.91
    assert draft.duplicate.dup_type == "same_source_followup"
    assert draft.duplicate.action == "attach"
    assert draft.duplicate.target_ticket_id == "TKT-1042"
    assert draft.duplicate.target_kind == "ticket"
    assert draft.clarification_draft in (None, "")

    attached = []
    apply_agent_action(
        draft,
        "attach",
        {},
        attach_to_existing=lambda tid, d: attached.append(tid) or {"ok": True},
    )
    assert attached == ["TKT-1042"]


def test_e2e_unrelated_email_no_ticket(
    customer_db, open_tickets, acme_gate_rules
):
    result = run_intake_pipeline(
        {
            "channel": "email",
            "from": "jane.chen@contoso.com",
            "subject": "Team lunch Friday",
            "body": "Please join us for lunch at noon, no IT issue.",
        },
        customer_db=customer_db,
        open_tickets=open_tickets,
        rules=acme_gate_rules,
        deps={"relevance_model": lambda t: 0.1},
    )
    assert result == {"status": "invalid", "reason": "not_ticket_related"}


def test_e2e_pending_path_does_not_send_created_notification(
    scenario_b_input, customer_db, open_tickets, acme_gate_rules, scenario_b_fields
):
    notes = []
    run_intake_pipeline(
        scenario_b_input,
        customer_db=customer_db,
        open_tickets=open_tickets,
        rules=acme_gate_rules,
        deps={
            "relevance_model": lambda t: 0.85,
            "extract_field": _extract_from(scenario_b_fields),
            "similarity": lambda *a: 0.1,
            "classify_category": lambda *a, **k: scenario_b_fields["category"],
            "classify_priority": lambda *a, **k: scenario_b_fields["priority"],
            "render_clarification_template": lambda **k: "c",
            "send_customer_ack": lambda e: notes.append("ack"),
            "notify_customer_created": lambda d: notes.append("created"),
        },
    )
    assert "ack" in notes
    assert "created" not in notes
