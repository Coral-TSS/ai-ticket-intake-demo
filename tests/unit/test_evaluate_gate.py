"""TC-4.8-* evaluate_gate / secondary_review（spec §4.8）"""

from __future__ import annotations

from intake.models import DuplicateSuggestion, FieldSuggestion
from intake.pipeline import evaluate_gate, secondary_review


def test_secondary_review_passes_when_all_p0_ok(draft_from_fields):
    draft = draft_from_fields()
    result = secondary_review(draft)
    assert result["ok"] is True
    assert result["reasons"] == []


def test_secondary_review_empty_value(draft_from_fields):
    fields = draft_from_fields().fields.copy()
    fields["summary"] = FieldSuggestion(None, 0.9, ["e"])
    draft = draft_from_fields(fields=fields)
    result = secondary_review(draft)
    assert result["ok"] is False
    assert any("summary:empty" == r for r in result["reasons"])


def test_secondary_review_no_evidence(draft_from_fields):
    fields = draft_from_fields().fields.copy()
    fields["summary"] = FieldSuggestion("ok", 0.9, [])
    draft = draft_from_fields(fields=fields)
    result = secondary_review(draft)
    assert result["ok"] is False
    assert any("summary:no_evidence" == r for r in result["reasons"])


def test_secondary_review_low_confidence_boundary(draft_from_fields):
    """Confidence below 0.70 fails. 0.70 passes."""
    fields = draft_from_fields().fields.copy()
    fields["priority"] = FieldSuggestion("Medium", 0.69, ["e"])
    draft = draft_from_fields(fields=fields)
    assert secondary_review(draft)["ok"] is False

    fields["priority"] = FieldSuggestion("Medium", 0.70, ["e"])
    draft2 = draft_from_fields(fields=fields)
    # other fields still ok from scenario A
    assert secondary_review(draft2)["ok"] is True


def test_gate_g_conf_boundary(draft_from_fields, acme_gate_rules):
    pending = []
    # 0.84 fail
    draft = draft_from_fields(overall=0.84, complete=True, duplicate=None)
    out = evaluate_gate(
        draft, acme_gate_rules, notify_staff_pending=lambda d: pending.append(d)
    )
    assert out.route == "pending_review"
    assert "g_conf" in (out.gate_failures or [])

    # 0.85 pass gate (may still need secondary)
    draft2 = draft_from_fields(overall=0.85, complete=True, duplicate=None)
    out2 = evaluate_gate(
        draft2, acme_gate_rules, notify_staff_pending=lambda d: None
    )
    assert "g_conf" not in (out2.gate_failures or [])


def test_gate_forbids_security_incident(draft_from_fields, acme_gate_rules):
    fields = draft_from_fields().fields.copy()
    fields["category"] = FieldSuggestion("Security Incident", 0.95, ["e"])
    draft = draft_from_fields(fields=fields, overall=0.90, complete=True, duplicate=None)
    out = evaluate_gate(draft, acme_gate_rules, notify_staff_pending=lambda d: None)
    assert out.route == "pending_review"
    assert "g_cat" in (out.gate_failures or [])


def test_gate_must_complete(draft_from_fields, acme_gate_rules):
    draft = draft_from_fields(overall=0.90, complete=False, duplicate=None)
    out = evaluate_gate(draft, acme_gate_rules, notify_staff_pending=lambda d: None)
    assert "g_comp" in (out.gate_failures or [])
    assert out.route == "pending_review"


def test_gate_unresolved_duplicate(draft_from_fields, acme_gate_rules):
    draft = draft_from_fields(
        overall=0.90,
        complete=True,
        duplicate=DuplicateSuggestion(
            action="attach",
            target_ticket_id="TKT-1042",
            similarity=0.91,
            dup_type="same_source_followup",
            has_new_info=True,
        ),
    )
    out = evaluate_gate(draft, acme_gate_rules, notify_staff_pending=lambda d: None)
    assert "g_dup" in (out.gate_failures or [])


def test_gate_customer_matched(draft_from_fields, acme_gate_rules):
    draft = draft_from_fields(overall=0.90, complete=True, duplicate=None, company_id=None)
    out = evaluate_gate(draft, acme_gate_rules, notify_staff_pending=lambda d: None)
    assert "g_cust" in (out.gate_failures or [])


def test_all_gates_pass_then_secondary_ok_auto_submit(
    draft_from_fields, acme_gate_rules
):
    draft = draft_from_fields(overall=0.86, complete=True, duplicate=None)
    out = evaluate_gate(draft, acme_gate_rules, notify_staff_pending=lambda d: None)
    assert out.route == "auto_submit"
    assert out.route_reason == ["all_gates_passed", "secondary_review_ok"]
    assert out.gate_failures == []


def test_gates_pass_but_secondary_fails_pending(draft_from_fields, acme_gate_rules):
    fields = draft_from_fields().fields.copy()
    fields["summary"] = FieldSuggestion("x", 0.95, [])  # no evidence
    draft = draft_from_fields(
        fields=fields, overall=0.86, complete=True, duplicate=None
    )
    pending = []
    out = evaluate_gate(
        draft, acme_gate_rules, notify_staff_pending=lambda d: pending.append(1)
    )
    assert out.route == "pending_review"
    assert pending
    assert out.route_reason and any("no_evidence" in r for r in out.route_reason)
