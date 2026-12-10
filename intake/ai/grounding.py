"""Drop model output that is not supported by the source text."""

from __future__ import annotations

import re

from intake.models import CATEGORIES, PRIORITIES, FieldSuggestion

_ASSET = re.compile(r"\b[A-Z]{1,6}-?[A-Z0-9]*\d[A-Z0-9-]*\b")


def quotes_in_source(evidence: list[str] | None, source: str) -> list[str]:
    """Keep only evidence strings that are verbatim substrings of the source."""
    haystack = (source or "").lower()
    kept: list[str] = []
    for item in evidence or []:
        if not isinstance(item, str):
            continue
        snippet = item.strip()
        if snippet and snippet.lower() in haystack:
            kept.append(snippet)
    return kept


def grounded_field(
    *,
    field_name: str,
    value,
    confidence: float,
    evidence: list[str] | None,
    source: str,
) -> FieldSuggestion:
    """Accept a suggestion only when its evidence is quoted from the source.

    Category and priority are labels, not facts copied from the message. They
    still need a real quote. If the quote is missing or forged, the confidence
    is held under the auto-submit bar and the evidence list is cleared so the
    draft waits for a person. Free-text facts with no quote are discarded.
    """
    quotes = quotes_in_source(evidence, source)
    try:
        score = float(confidence)
    except (TypeError, ValueError):
        score = 0.0
    score = max(0.0, min(1.0, score))

    if field_name == "category":
        label = value if value in CATEGORIES else None
        if label is None or not quotes:
            return FieldSuggestion("Other" if label is None else label, min(score, 0.59) if label else 0.4, [])
        return FieldSuggestion(label, score, quotes)

    if field_name == "priority":
        label = value if value in PRIORITIES else None
        if label is None or not quotes:
            return FieldSuggestion("Low" if label is None else label, min(score, 0.59) if label else 0.4, [])
        return FieldSuggestion(label, score, quotes)

    if value is None or (isinstance(value, str) and not value.strip()):
        return FieldSuggestion(None, 0.0, [])
    if not quotes:
        return FieldSuggestion(None, 0.0, [])
    text = str(value).strip()
    return FieldSuggestion(text, score, quotes)


def clarification_invents_facts(text: str, source: str) -> bool:
    """True when a clarification draft names an asset tag that is not in the source."""
    source_l = (source or "").lower()
    for token in _ASSET.findall(text or ""):
        if token.lower() not in source_l:
            return True
    return False
