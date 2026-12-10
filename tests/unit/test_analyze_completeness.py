"""TC-4.6-* analyze_completeness / is_ambiguous（spec §4.6）"""

from __future__ import annotations

from intake.models import FieldSuggestion
from intake.pipeline import analyze_completeness, is_ambiguous


def test_is_ambiguous_false_when_marker_but_word_count_ge_40():
    """Scenario A contains 'help' but has at least 40 words, so it is not ambiguous."""
    body = (
        "Since 9 AM today, Outlook on my laptop cannot send or receive emails. "
        "New messages stay in the Outbox, and the inbox has not updated since then. "
        "Two other people on my team in Sales have the same problem. "
        "Please help as soon as possible."
    )
    assert len(body.split()) >= 40
    assert is_ambiguous("Outlook cannot send or receive emails for Sales team", body) is False


def test_is_ambiguous_true_for_scenario_b_short_with_markers(scenario_b_input):
    body = scenario_b_input["body"]
    assert len(body.split()) < 40
    assert is_ambiguous("Printer issue reported (details unclear)", body) is True


def test_is_ambiguous_false_when_no_markers(scenario_c_input):
    body = scenario_c_input["body"]
    assert is_ambiguous(body, body) is False


def test_missing_p0_field_marked_and_incomplete(draft_from_fields, portal_event):
    fields = draft_from_fields().fields.copy()
    fields["priority"] = FieldSuggestion(None, 0.0, [])
    draft = draft_from_fields(fields=fields, complete=True)
    out = analyze_completeness(
        draft,
        portal_event,
        render_clarification_template=lambda **k: "DRAFT",
    )
    assert "priority" in out.missing_fields
    assert out.complete is False
    assert out.clarification_draft == "DRAFT"


def test_p1_missing_listed_but_does_not_block_complete(draft_from_fields, portal_event):
    """Missing device, impact, or contact is listed but does not clear complete when P0 is fine."""
    fields = draft_from_fields().fields.copy()
    fields["device"] = FieldSuggestion(None, 0.0, [])
    fields["impact"] = FieldSuggestion(None, 0.0, [])
    # contact is already filled
    draft = draft_from_fields(fields=fields)
    # force is_ambiguous via injecting — analyze calls is_ambiguous on implementation
    # For RED we only assert contract once implemented; here we call and expect behavior.
    out = analyze_completeness(
        draft,
        portal_event,
        render_clarification_template=lambda **k: "X",
    )
    assert "device" in out.missing_fields
    assert "impact" in out.missing_fields
    # P0 is complete and scenario A is not ambiguous.
    assert out.complete is True
    assert out.clarification_draft is None


def test_ambiguous_summary_makes_incomplete(draft_from_fields, email_event_b, scenario_b_fields):
    draft = draft_from_fields(fields=scenario_b_fields, overall=0.48)
    out = analyze_completeness(
        draft,
        email_event_b,
        render_clarification_template=lambda **k: "clarify",
    )
    assert out.complete is False
    assert "summary" in out.ambiguous_fields or "description" in out.ambiguous_fields
    assert out.clarification_draft
    # device is not invented
    assert draft.fields["device"].value is None


def test_does_not_fabricate_missing_values(draft_from_fields, email_event_b, scenario_b_fields):
    draft = draft_from_fields(fields=scenario_b_fields)
    analyze_completeness(
        draft,
        email_event_b,
        render_clarification_template=lambda **k: "c",
    )
    assert draft.fields["device"].value is None
    assert draft.fields["impact"].value is None
