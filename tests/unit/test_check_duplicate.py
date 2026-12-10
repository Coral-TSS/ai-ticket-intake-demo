"""TC-4.5-* check_duplicate（spec §4.5）"""

from __future__ import annotations

import pytest

from intake.models import DuplicateSuggestion, MockExistingTicket
from intake.pipeline import check_duplicate


def test_skips_cross_company_tickets(draft_from_fields, open_tickets):
    draft = draft_from_fields(company_id="co_northwind")
    called = []

    def sim(*args):
        called.append(args)
        return 0.99

    result = check_duplicate(
        draft,
        open_tickets,
        threshold=0.80,
        similarity=sim,
        same_source=lambda d, t: True,
        detect_new_info=lambda d, t: True,
    )
    assert result["is_duplicate"] is False
    assert draft.duplicate is None
    assert called == []


def test_takes_highest_similarity_among_same_company(draft_from_fields):
    draft = draft_from_fields()
    tickets = [
        MockExistingTicket(
            id="TKT-1",
            company_id="co_contoso",
            summary="a",
            description="a",
            category="Other",
            priority="Low",
            status="New",
            source="email",
            contact_email="x@contoso.com",
        ),
        MockExistingTicket(
            id="TKT-2",
            company_id="co_contoso",
            summary="b",
            description="b",
            category="Other",
            priority="Low",
            status="New",
            source="email",
            contact_email="x@contoso.com",
        ),
    ]
    scores = {"TKT-1": 0.70, "TKT-2": 0.91}

    def sim(s1, d1, s2, d2):
        for t in tickets:
            if t.summary == s2:
                return scores[t.id]
        return 0.0

    # simpler: bind by description identity
    def sim2(sum_d, desc_d, sum_t, desc_t):
        if sum_t == "a":
            return 0.70
        if sum_t == "b":
            return 0.91
        return 0.0

    result = check_duplicate(
        draft,
        tickets,
        similarity=sim2,
        same_source=lambda d, t: False,
        detect_new_info=lambda d, t: True,
    )
    assert result["is_duplicate"] is True
    assert draft.duplicate.target_ticket_id == "TKT-2"
    assert draft.duplicate.similarity == 0.91


def test_score_below_0_80_clears_duplicate(draft_from_fields, open_tickets):
    draft = draft_from_fields()
    result = check_duplicate(
        draft,
        open_tickets,
        threshold=0.80,
        similarity=lambda *a: 0.79,
        same_source=lambda d, t: True,
        detect_new_info=lambda d, t: True,
    )
    assert result["is_duplicate"] is False
    assert draft.duplicate is None


def test_boundary_score_0_80_is_hit(draft_from_fields, open_tickets):
    """A score of 0.80 is a hit. Only a score below 0.80 is a miss."""
    draft = draft_from_fields()
    result = check_duplicate(
        draft,
        open_tickets,
        threshold=0.80,
        similarity=lambda *a: 0.80,
        same_source=lambda d, t: True,
        detect_new_info=lambda d, t: True,
    )
    assert result["is_duplicate"] is True
    assert draft.duplicate is not None
    assert draft.duplicate.similarity == 0.80


def test_same_source_followup_type(draft_from_fields, open_tickets):
    draft = draft_from_fields()
    result = check_duplicate(
        draft,
        open_tickets,
        similarity=lambda *a: 0.91,
        same_source=lambda d, t: True,
        detect_new_info=lambda d, t: True,
    )
    assert draft.duplicate.dup_type == "same_source_followup"


def test_multi_source_type(draft_from_fields, open_tickets):
    draft = draft_from_fields()
    check_duplicate(
        draft,
        open_tickets,
        similarity=lambda *a: 0.91,
        same_source=lambda d, t: False,
        detect_new_info=lambda d, t: True,
    )
    assert draft.duplicate.dup_type == "multi_source"


def test_has_new_info_suggests_attach(draft_from_fields, open_tickets):
    draft = draft_from_fields()
    check_duplicate(
        draft,
        open_tickets,
        similarity=lambda *a: 0.91,
        same_source=lambda d, t: True,
        detect_new_info=lambda d, t: True,
    )
    assert draft.duplicate.action == "attach"
    assert draft.duplicate.has_new_info is True
    assert draft.requires_human is True


def test_no_new_info_suggests_ignore(draft_from_fields, open_tickets):
    draft = draft_from_fields()
    check_duplicate(
        draft,
        open_tickets,
        similarity=lambda *a: 0.91,
        same_source=lambda d, t: True,
        detect_new_info=lambda d, t: False,
    )
    assert draft.duplicate.action == "ignore"
    assert draft.duplicate.has_new_info is False
    assert draft.requires_human is True
    assert draft.duplicate.target_kind == "ticket"


def _pending(draft_from_fields, draft_id, *, company_id="co_contoso", summary="shared drive"):
    draft = draft_from_fields(
        draft_id=draft_id,
        status="pending_review",
        company_id=company_id,
    )
    draft.fields = dict(draft.fields)
    draft.fields["summary"] = type(draft.fields["summary"])(summary, 0.9, ["shared drive"])
    draft.portal_user_email = "jane.chen@contoso.com"
    draft.source_channel = "portal"
    return draft


def test_pending_draft_above_threshold_is_a_duplicate(draft_from_fields):
    earlier = _pending(draft_from_fields, "dft_earlier")
    incoming = draft_from_fields(draft_id="dft_new")
    incoming.source_from = "jane.chen@contoso.com"
    incoming.source_channel = "email"
    result = check_duplicate(
        incoming,
        [],
        similarity=lambda *a: 0.95,
        same_source=lambda d, t: False,
        detect_new_info=lambda d, t: False,
        pending_drafts=[earlier],
    )
    assert result["is_duplicate"] is True
    assert incoming.duplicate.target_kind == "pending_draft"
    assert incoming.duplicate.target_ticket_id == "dft_earlier"
    assert incoming.duplicate.target_summary == "shared drive"
    assert incoming.duplicate.similarity == 0.95
    assert incoming.duplicate.action == "ignore"


def test_pending_draft_below_threshold_is_not_a_duplicate(draft_from_fields):
    earlier = _pending(draft_from_fields, "dft_earlier")
    incoming = draft_from_fields(draft_id="dft_new")
    result = check_duplicate(
        incoming,
        [],
        similarity=lambda *a: 0.79,
        same_source=lambda d, t: True,
        detect_new_info=lambda d, t: True,
        pending_drafts=[earlier],
    )
    assert result["is_duplicate"] is False
    assert incoming.duplicate is None


def test_does_not_compare_a_draft_with_itself(draft_from_fields):
    draft = draft_from_fields(draft_id="dft_self", status="pending_review")
    calls = []

    def sim(*args):
        calls.append(args)
        return 1.0

    result = check_duplicate(
        draft,
        [],
        similarity=sim,
        same_source=lambda d, t: True,
        detect_new_info=lambda d, t: True,
        pending_drafts=[draft],
    )
    assert result["is_duplicate"] is False
    assert draft.duplicate is None
    assert calls == []


def test_skips_pending_draft_from_another_company(draft_from_fields):
    other = _pending(draft_from_fields, "dft_other", company_id="co_northwind")
    incoming = draft_from_fields(draft_id="dft_new")
    calls = []
    result = check_duplicate(
        incoming,
        [],
        similarity=lambda *a: calls.append(a) or 0.99,
        same_source=lambda d, t: True,
        detect_new_info=lambda d, t: True,
        pending_drafts=[other],
    )
    assert result["is_duplicate"] is False
    assert incoming.duplicate is None
    assert calls == []


def test_submitted_draft_is_not_a_duplicate_target(draft_from_fields):
    submitted = _pending(draft_from_fields, "dft_done")
    submitted.status = "submitted"
    incoming = draft_from_fields(draft_id="dft_new")
    result = check_duplicate(
        incoming,
        [],
        similarity=lambda *a: 1.0,
        same_source=lambda d, t: True,
        detect_new_info=lambda d, t: True,
        pending_drafts=[submitted],
    )
    assert result["is_duplicate"] is False
    assert incoming.duplicate is None


def test_open_ticket_wins_a_tie_and_a_higher_score(draft_from_fields, open_tickets):
    earlier = _pending(draft_from_fields, "dft_earlier", summary="other")
    incoming = draft_from_fields(draft_id="dft_new")

    def tied(sum_d, desc_d, sum_t, desc_t):
        return 0.90

    tied_result = check_duplicate(
        incoming,
        open_tickets,
        similarity=tied,
        same_source=lambda d, t: True,
        detect_new_info=lambda d, t: True,
        pending_drafts=[earlier],
    )
    assert tied_result["is_duplicate"] is True
    assert incoming.duplicate.target_kind == "ticket"
    assert incoming.duplicate.target_ticket_id == "TKT-1042"
    assert incoming.duplicate.action == "attach"

    def ticket_higher(sum_d, desc_d, sum_t, desc_t):
        if sum_t == "other":
            return 0.85
        return 0.91

    higher = check_duplicate(
        draft_from_fields(draft_id="dft_next"),
        open_tickets,
        similarity=ticket_higher,
        same_source=lambda d, t: True,
        detect_new_info=lambda d, t: True,
        pending_drafts=[earlier],
    )
    assert higher["is_duplicate"] is True
    assert higher["suggestion"].target_kind == "ticket"
    assert higher["suggestion"].target_ticket_id == "TKT-1042"


def test_pending_draft_wins_when_it_scores_higher_than_open_tickets(draft_from_fields, open_tickets):
    earlier = _pending(draft_from_fields, "dft_earlier", summary="shared drive")
    incoming = draft_from_fields(draft_id="dft_new")

    def sim(sum_d, desc_d, sum_t, desc_t):
        if sum_t == "shared drive":
            return 0.97
        return 0.25

    result = check_duplicate(
        incoming,
        open_tickets,
        similarity=sim,
        same_source=lambda d, t: False,
        detect_new_info=lambda d, t: True,
        pending_drafts=[earlier],
    )
    assert result["is_duplicate"] is True
    assert incoming.duplicate.target_kind == "pending_draft"
    assert incoming.duplicate.target_ticket_id == "dft_earlier"
    assert incoming.duplicate.similarity == 0.97
    assert incoming.duplicate.action == "attach"


def test_legacy_duplicate_json_defaults_to_a_ticket():
    from intake.store import draft_from_dict, draft_to_dict

    loaded = draft_from_dict(
        {
            "draft_id": "dft_old",
            "event_id": "evt_old",
            "fields": {"summary": {"value": "VPN", "confidence": 0.9, "evidence": []}},
            "duplicate": {
                "action": "attach",
                "target_ticket_id": "TKT-1042",
                "similarity": 0.91,
                "dup_type": "same_source_followup",
                "has_new_info": True,
            },
        }
    )
    assert loaded.duplicate.target_kind == "ticket"
    assert loaded.duplicate.target_summary == ""
    loaded.duplicate.target_kind = "pending_draft"
    loaded.duplicate.target_summary = "Finance shared drive will not open"
    again = draft_from_dict(draft_to_dict(loaded))
    assert again.duplicate.target_kind == "pending_draft"
    assert again.duplicate.target_summary == "Finance shared drive will not open"
