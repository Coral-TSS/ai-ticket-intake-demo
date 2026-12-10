"""TC-4.2-* is_ticket_related（spec §4.2）"""

from __future__ import annotations

import pytest

from intake.pipeline import is_ticket_related


def test_score_above_threshold_is_related(portal_event):
    result = is_ticket_related(
        portal_event,
        threshold=0.55,
        relevance_model=lambda text: 0.90,
        top_keywords=lambda text: ["outlook", "email"],
    )
    assert result["related"] is True
    assert result["score"] == 0.90
    assert "outlook" in result["evidence"]


def test_score_below_threshold_is_unrelated_and_logged(portal_event):
    logs = []
    result = is_ticket_related(
        portal_event,
        threshold=0.55,
        relevance_model=lambda text: 0.40,
        top_keywords=lambda text: ["lunch"],
        log_invalid_path=lambda *a, **k: logs.append(k or a),
    )
    assert result["related"] is False
    assert result["score"] == 0.40
    assert logs, "an unrelated message is logged"


def test_boundary_score_0_55_is_related(portal_event):
    """A score of 0.55 is related."""
    result = is_ticket_related(
        portal_event,
        threshold=0.55,
        relevance_model=lambda text: 0.55,
        top_keywords=lambda text: ["ticket"],
    )
    assert result["related"] is True
    assert result["score"] == 0.55


def test_boundary_just_below_threshold_unrelated(portal_event):
    result = is_ticket_related(
        portal_event,
        threshold=0.55,
        relevance_model=lambda text: 0.549,
        top_keywords=lambda text: [],
        log_invalid_path=lambda *a, **k: None,
    )
    assert result["related"] is False
