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
