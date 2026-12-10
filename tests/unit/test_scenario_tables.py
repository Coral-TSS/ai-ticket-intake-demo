"""Stub provider output against the spec's scenario tables. No live model."""

from __future__ import annotations

from intake.pipeline import run_intake_pipeline


def test_scenario_a_confidences_match_the_spec_table(
    scenario_a_input, customer_db, open_tickets, acme_gate_rules
):
    result = run_intake_pipeline(
        scenario_a_input,
        customer_db=customer_db,
        open_tickets=open_tickets,
        rules=acme_gate_rules,
    )
    draft = result["draft"]
    fields = draft.fields
    assert result["status"] == "submitted"
    assert fields["summary"].value == "Outlook cannot send or receive emails for Sales team"
    assert fields["summary"].confidence == 0.92
    assert fields["description"].confidence == 0.90
    assert fields["company"].value == "Contoso Retail"
    assert fields["company"].confidence == 0.98
    assert fields["priority"].value == "Medium"
    assert fields["priority"].confidence == 0.86
    assert fields["category"].value == "Email / M365"
    assert fields["category"].confidence == 0.91
    assert fields["source"].value == "portal"
    assert fields["source"].confidence == 1.0
    assert fields["contact"].value == "Jane Chen"
    assert fields["contact"].confidence == 0.95
    assert fields["device"].value is None
    assert fields["impact"].value is None
    assert draft.overall_confidence == 0.86
    assert draft.duplicate is None


def test_scenario_b_confidences_match_the_spec_table(
    scenario_b_input, customer_db, open_tickets, acme_gate_rules
):
    result = run_intake_pipeline(
        scenario_b_input,
        customer_db=customer_db,
        open_tickets=open_tickets,
        rules=acme_gate_rules,
    )
    draft = result["draft"]
    fields = draft.fields
    assert result["status"] == "pending_review"
    assert fields["summary"].value == "Printer issue reported (details unclear)"
    assert fields["summary"].confidence == 0.62
    assert fields["company"].value == "Contoso Retail"
    assert fields["company"].confidence == 0.86
    assert fields["category"].value == "Software / Application"
    assert fields["category"].confidence == 0.48
    assert fields["priority"].value == "Medium"
    assert fields["priority"].confidence == 0.55
    assert fields["contact"].value == "Alex"
    assert fields["contact"].confidence == 0.50
    assert fields["device"].value is None
    assert fields["impact"].value is None
    assert draft.clarification_draft
    assert "Which printer" in draft.clarification_draft
    assert "incomplete" in draft.flags
    assert "unclear_issue_or_category" in draft.flags


def test_scenario_c_duplicate_table(
    scenario_c_input, customer_db, open_tickets, acme_gate_rules
):
    result = run_intake_pipeline(
        scenario_c_input,
        customer_db=customer_db,
        open_tickets=open_tickets,
        rules=acme_gate_rules,
    )
    draft = result["draft"]
    assert result["status"] == "pending_review"
    assert draft.duplicate is not None
    assert draft.duplicate.target_ticket_id == "TKT-1042"
    assert draft.duplicate.similarity == 0.91
    assert draft.duplicate.dup_type == "same_source_followup"
    assert draft.duplicate.action == "attach"
    assert draft.duplicate.has_new_info is True
    assert draft.clarification_draft in (None, "")
    assert "duplicate_candidate" in draft.flags
