"""TC-4.3-* structure_ticket（spec §4.3）"""

from __future__ import annotations

from intake.models import TARGET_FIELDS, FieldSuggestion
from intake.pipeline import structure_ticket


def test_iterates_all_target_fields(portal_event):
    seen = []

    def extract(subject, body, name):
        seen.append(name)
        return FieldSuggestion(value=f"v-{name}", confidence=0.9, evidence=[name])

    draft = structure_ticket(portal_event, extract_field=extract)
    # source is taken from the channel; every other field is extracted
    assert set(seen) == set(TARGET_FIELDS) - {"source"}
    assert set(draft.fields.keys()) == set(TARGET_FIELDS)


def test_source_field_taken_from_channel_with_confidence_1(portal_event):
    draft = structure_ticket(
        portal_event,
        extract_field=lambda s, b, n: FieldSuggestion(None, 0.0, []),
    )
    assert draft.fields["source"].value == "portal"
    assert draft.fields["source"].confidence == 1.0
    assert any("portal" in e for e in draft.fields["source"].evidence)


def test_missing_extraction_yields_null_and_zero_confidence_no_fabrication(portal_event):
    def extract(subject, body, name):
        return FieldSuggestion(value=None, confidence=0.0, evidence=[])

    draft = structure_ticket(portal_event, extract_field=extract)
    assert draft.fields["device"].value is None
    assert draft.fields["device"].confidence == 0.0


def test_overall_confidence_is_min_nonzero(portal_event):
    """Min-nonzero rule only. The 0.80 impact value is not scenario A."""
    mapping = {
        "summary": FieldSuggestion("s", 0.92, ["e"]),
        "description": FieldSuggestion("d", 0.90, ["e"]),
        "company": FieldSuggestion("c", 0.98, ["e"]),
        "priority": FieldSuggestion("Medium", 0.86, ["e"]),
        "category": FieldSuggestion("Email / M365", 0.91, ["e"]),
        "contact": FieldSuggestion("Jane", 0.95, ["e"]),
        "device": FieldSuggestion(None, 0.0, []),
        "impact": FieldSuggestion("x", 0.80, ["e"]),
    }

    def extract(subject, body, name):
        return mapping[name]

    draft = structure_ticket(portal_event, extract_field=extract)
    # min nonzero among fields including source=1.0 → 0.80
    assert draft.overall_confidence == 0.80


def test_event_id_copied_to_draft(portal_event):
    draft = structure_ticket(
        portal_event,
        extract_field=lambda s, b, n: FieldSuggestion("x", 0.9, ["e"]),
    )
    assert draft.event_id == portal_event.event_id
