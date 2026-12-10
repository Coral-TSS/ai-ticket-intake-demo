"""TC-4.9-* apply_agent_action (spec section 4.9).

Detail-page actions:
- Confirm attach -> action "attach"
- Confirm submit -> action "submit"
- Create new anyway -> action "create_new" (clears the duplicate, then submits)
- Ignore -> action "ignore" (draft.status = "rejected")
- Reject -> action "reject"
"""

from __future__ import annotations

import pytest

from intake.models import DuplicateSuggestion, FieldSuggestion
from intake.pipeline import AgentActionError, apply_agent_action


def test_edits_update_value_confidence_evidence_and_audit(draft_from_fields):
    draft = draft_from_fields()
    submitted = []

    result = apply_agent_action(
        draft,
        "submit",
        {"category": "Hardware / Printer", "device": "3F-HP-402"},
        submit_to_mock_psa_fn=lambda d: submitted.append(d) or {"ok": True, "ticket": {"id": "PSA-1"}},
    )
    assert draft.fields["category"].value == "Hardware / Printer"
    assert draft.fields["category"].confidence == 1.0
    assert "agent_edit" in draft.fields["category"].evidence
    assert draft.fields["device"].value == "3F-HP-402"
    assert "agent_edit" in draft.fields["device"].evidence
    assert any(a.get("field") == "category" for a in draft.audit)
    assert submitted


def test_unchanged_fields_not_touched(draft_from_fields):
    draft = draft_from_fields()
    old_summary = draft.fields["summary"].value
    old_conf = draft.fields["summary"].confidence
    apply_agent_action(
        draft,
        "submit",
        {"category": "Hardware / Printer"},
        submit_to_mock_psa_fn=lambda d: {"ok": True, "ticket": {"id": "PSA-1"}},
    )
    assert draft.fields["summary"].value == old_summary
    assert draft.fields["summary"].confidence == old_conf
    assert "agent_edit" not in draft.fields["summary"].evidence


def test_submit_errors_when_p0_missing(draft_from_fields):
    fields = draft_from_fields().fields.copy()
    fields["priority"] = FieldSuggestion(None, 0.0, [])
    draft = draft_from_fields(fields=fields)
    with pytest.raises((AgentActionError, ValueError)):
        apply_agent_action(
            draft,
            "submit",
            {},
            submit_to_mock_psa_fn=lambda d: {"ok": True},
        )


def test_attach_errors_without_duplicate(draft_from_fields):
    draft = draft_from_fields(duplicate=None)
    with pytest.raises((AgentActionError, ValueError)):
        apply_agent_action(
            draft,
            "attach",
            {},
            attach_to_existing=lambda tid, d: {"ok": True},
        )


def test_attach_calls_target(draft_from_fields):
    draft = draft_from_fields(
        duplicate=DuplicateSuggestion(
            action="attach",
            target_ticket_id="TKT-1042",
            similarity=0.91,
            dup_type="same_source_followup",
            has_new_info=True,
        )
    )
    calls = []
    apply_agent_action(
        draft,
        "attach",
        {},
        attach_to_existing=lambda tid, d: calls.append(tid) or {"ok": True, "note": True},
    )
    assert calls == ["TKT-1042"]


def test_reject_sets_status(draft_from_fields):
    draft = draft_from_fields()
    out = apply_agent_action(draft, "reject", {})
    assert out.status == "rejected" or draft.status == "rejected"


def test_submit_blocked_while_duplicate_unresolved(draft_from_fields):
    """Confirm submit must not open a new ticket while a duplicate is still set."""
    draft = draft_from_fields(
        duplicate=DuplicateSuggestion(
            action="attach",
            target_ticket_id="TKT-1042",
            similarity=0.91,
            dup_type="same_source_followup",
            has_new_info=True,
        ),
        flags=["duplicate_candidate"],
    )
    called = []
    with pytest.raises(AgentActionError, match="unresolved duplicate"):
        apply_agent_action(
            draft,
            "submit",
            {},
            submit_to_mock_psa_fn=lambda d: called.append(d) or {"ok": True, "ticket": {"id": "PSA-2"}},
        )
    assert called == []
    assert draft.duplicate is not None
    assert draft.duplicate.target_ticket_id == "TKT-1042"
    assert "duplicate_candidate" in draft.flags


def test_force_create_new_clears_duplicate(draft_from_fields):
    """Create new anyway: clear the duplicate override, then submit.

    The detail page asks for a second confirmation before it sends this action.
    """
    draft = draft_from_fields(
        duplicate=DuplicateSuggestion(
            action="attach",
            target_ticket_id="TKT-1042",
            similarity=0.91,
            dup_type="same_source_followup",
            has_new_info=True,
        ),
        flags=["duplicate_candidate"],
    )
    submitted = []

    def _submit(d):
        submitted.append(d)
        return {"ok": True, "ticket": {"id": "PSA-9"}}

    apply_agent_action(
        draft,
        "create_new",
        {},
        submit_to_mock_psa_fn=_submit,
    )
    assert draft.duplicate is None
    assert "duplicate_candidate" not in draft.flags
    assert len(submitted) == 1
    assert submitted[0].duplicate is None


def test_attach_refuses_a_pending_draft_target(draft_from_fields):
    """Attach writes a note on a PSA ticket. A pending draft has no ticket."""
    draft = draft_from_fields(
        duplicate=DuplicateSuggestion(
            action="attach",
            target_ticket_id="dft_earlier",
            similarity=1.0,
            dup_type="multi_source",
            has_new_info=True,
            target_kind="pending_draft",
            target_summary="Finance shared drive will not open",
        ),
        flags=["duplicate_candidate"],
    )
    calls = []
    with pytest.raises(AgentActionError, match="pending draft is not a ticket"):
        apply_agent_action(
            draft,
            "attach",
            {},
            attach_to_existing=lambda tid, d: calls.append(tid) or {"ok": True},
        )
    assert calls == []
    assert draft.status != "attached"
    assert draft.duplicate is not None
    assert draft.duplicate.target_ticket_id == "dft_earlier"
    assert "duplicate_candidate" in draft.flags


def test_create_new_clears_a_pending_draft_duplicate(draft_from_fields):
    draft = draft_from_fields(
        duplicate=DuplicateSuggestion(
            action="ignore",
            target_ticket_id="dft_earlier",
            similarity=1.0,
            dup_type="multi_source",
            has_new_info=False,
            target_kind="pending_draft",
        ),
        flags=["duplicate_candidate"],
    )
    submitted = []
    apply_agent_action(
        draft,
        "create_new",
        {},
        submit_to_mock_psa_fn=lambda d: submitted.append(d) or {"ok": True, "ticket": {"id": "PSA-3"}},
    )
    assert draft.duplicate is None
    assert "duplicate_candidate" not in draft.flags
    assert len(submitted) == 1


def test_ignore_action_sets_rejected(draft_from_fields):
    """Ignore sets draft.status to rejected (the UI labels it Ignored)."""
    draft = draft_from_fields(
        duplicate=DuplicateSuggestion(
            action="ignore",
            target_ticket_id="TKT-1042",
            similarity=0.91,
            dup_type="same_source_followup",
            has_new_info=False,
        )
    )
    out = apply_agent_action(draft, "ignore", {})
    assert draft.status == "rejected"
    assert out.status == "rejected"
