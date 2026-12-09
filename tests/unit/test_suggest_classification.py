"""TC-4.7-* suggest_classification（spec §4.7）"""

from __future__ import annotations

from intake.models import FieldSuggestion
from intake.pipeline import suggest_classification


def test_writes_category_and_priority(draft_from_fields, portal_event):
    draft = draft_from_fields()
    out = suggest_classification(
        draft,
        portal_event,
        classify_category=lambda *a, **k: FieldSuggestion(
            "Email / M365", 0.91, ["Outlook"]
        ),
        classify_priority=lambda *a, **k: FieldSuggestion("Medium", 0.86, ["asap"]),
    )
    assert out.fields["category"].value == "Email / M365"
    assert out.fields["priority"].value == "Medium"
    assert "unclear_issue_or_category" not in out.flags


def test_low_category_confidence_marks_unclear(draft_from_fields, portal_event):
    draft = draft_from_fields()
    out = suggest_classification(
        draft,
        portal_event,
        classify_category=lambda *a, **k: FieldSuggestion(
            "Software / Application", 0.48, ["x"]
        ),
        classify_priority=lambda *a, **k: FieldSuggestion("Medium", 0.80, ["x"]),
    )
    assert "unclear_issue_or_category" in out.flags
    assert out.requires_human is True


def test_low_priority_confidence_marks_unclear(draft_from_fields, portal_event):
    """Confidence below 0.60 is unclear. 0.60 is not unclear from confidence alone."""
    draft = draft_from_fields()
    out = suggest_classification(
        draft,
        portal_event,
        classify_category=lambda *a, **k: FieldSuggestion("Email / M365", 0.90, ["x"]),
        classify_priority=lambda *a, **k: FieldSuggestion("Medium", 0.59, ["x"]),
    )
    assert "unclear_issue_or_category" in out.flags


def test_boundary_0_60_category_not_unclear_by_confidence_alone(
    draft_from_fields, portal_event
):
    draft = draft_from_fields(ambiguous_fields=[])
    out = suggest_classification(
        draft,
        portal_event,
        classify_category=lambda *a, **k: FieldSuggestion("Email / M365", 0.60, ["x"]),
        classify_priority=lambda *a, **k: FieldSuggestion("Medium", 0.60, ["x"]),
    )
    assert "unclear_issue_or_category" not in out.flags


def test_ambiguous_summary_marks_unclear(draft_from_fields, portal_event):
    draft = draft_from_fields(ambiguous_fields=["summary"])
    out = suggest_classification(
        draft,
        portal_event,
        classify_category=lambda *a, **k: FieldSuggestion("Other", 0.90, ["x"]),
        classify_priority=lambda *a, **k: FieldSuggestion("Low", 0.90, ["x"]),
    )
    assert "unclear_issue_or_category" in out.flags
    assert out.requires_human is True
