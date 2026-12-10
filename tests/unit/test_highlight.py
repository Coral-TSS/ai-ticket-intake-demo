"""Original-message highlights stay on the source text.

Single-character evidence used to be string-replaced into HTML that already
contained <mark> tags, so letters from the tag name were rewritten and the
draft page showed fragments such as <rk>ark>.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser

from fastapi.testclient import TestClient

from intake.ai.stub import StubProvider
from intake.models import TARGET_FIELDS, DraftTicket, FieldSuggestion
from intake.store import Store
from intake.web import create_app, highlight

SOURCE = (
    "Please mark this Outlook note: my laptop cannot send or receive emails. "
    "The inbox has not updated since then. "
    "Please help as soon as possible."
)
SUBJECT = "messages stuck and inbox not updating"
PHRASES = ("cannot send or receive", "as soon as possible")


class _MarkedHTML(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.stack: list[str] = []
        self.tags: list[str] = []
        self.marks: list[str] = []
        self._current: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.stack.append(tag)
        if tag == "mark":
            self._current = []

    def handle_endtag(self, tag):
        if not self.stack or self.stack[-1] != tag:
            raise AssertionError(f"unbalanced </{tag}>")
        self.stack.pop()
        if tag == "mark" and self._current is not None:
            self.marks.append("".join(self._current))
            self._current = None

    def handle_data(self, data):
        self.parts.append(data)
        if self._current is not None:
            self._current.append(data)

    def close(self):
        super().close()
        if self.stack:
            raise AssertionError(f"unclosed tags: {self.stack}")

    @property
    def text(self) -> str:
        return "".join(self.parts)


def _parse(html: str) -> _MarkedHTML:
    parser = _MarkedHTML()
    parser.feed(html)
    parser.close()
    leftover = re.sub(r"</?mark>", "", html)
    assert "<" not in leftover, html
    assert ">" not in leftover, html
    assert set(parser.tags) <= {"mark"}, parser.tags
    return parser


def _single_character_evidence() -> list[str]:
    """Letters from the message, including every letter in the mark tag."""
    quotes = [char for char in SOURCE if not char.isspace()]
    quotes.extend(list("mark<>/"))
    quotes.extend(["T", "w", "o", "O", "u", "t", "l", "k", " a ", "m"])
    return quotes


def test_single_character_evidence_does_not_break_highlight():
    quotes = _single_character_evidence() + list(PHRASES)
    rendered = str(highlight(SOURCE, quotes))
    parsed = _parse(rendered)

    assert parsed.text == SOURCE
    assert "<rk>" not in rendered
    for phrase in PHRASES:
        assert phrase in parsed.marks
        assert f"<mark>{phrase}</mark>" in rendered
    assert all(len(item) >= 2 for item in parsed.marks)
    assert "<mark>m</mark>" not in rendered
    assert "<mark>a</mark>" not in rendered
    assert "<mark>r</mark>" not in rendered
    assert "<mark>k</mark>" not in rendered


def test_longer_phrase_wins_over_a_shorter_overlap():
    source = "Please help as soon as possible."
    rendered = str(highlight(source, ["soon", "as soon as possible", "a", "s"]))
    assert rendered == "Please help <mark>as soon as possible</mark>."
    assert _parse(rendered).text == source


def test_highlight_escapes_html_in_the_message():
    source = "Cost is a < b & c"
    rendered = str(highlight(source, ["a < b", "<", "&", "a"]))
    assert rendered == "Cost is <mark>a &lt; b</mark> &amp; c"
    parsed = _parse(rendered)
    assert parsed.text == source
    assert parsed.marks == ["a < b"]


def test_draft_page_original_message_stays_the_source_text(tmp_path):
    store = Store(persist_path=str(tmp_path / "store.json"))
    fields = {
        name: FieldSuggestion(value="Noted", confidence=0.7, evidence=[])
        for name in TARGET_FIELDS
    }
    fields["priority"] = FieldSuggestion("Medium", 0.7, _single_character_evidence())
    fields["category"] = FieldSuggestion(
        "Email / M365",
        0.7,
        list("Outlook") + list("mark"),
    )
    fields["summary"] = FieldSuggestion(
        "Outlook cannot send or receive emails",
        0.9,
        list(PHRASES),
    )
    draft = DraftTicket(
        draft_id="dft_c10631e7",
        event_id="evt_highlight",
        msp_id="acme",
        fields=fields,
        overall_confidence=0.70,
        status="pending_review",
        route="pending_review",
        route_reason=["g_conf"],
    )
    draft.source_subject = SUBJECT
    draft.source_body = SOURCE
    draft.source_channel = "portal"
    draft.portal_user_name = "Jane Chen"
    draft.portal_user_email = "jane.chen@contoso.com"
    store.save_draft(draft)

    client = TestClient(create_app(store=store, provider=StubProvider()))
    page = client.get("/drafts/dft_c10631e7")
    assert page.status_code == 200

    subject_html = re.search(r'<h3 class="subject">(.*?)</h3>', page.text, flags=re.S)
    body_html = re.search(r'<div class="original">(.*?)</div>', page.text, flags=re.S)
    assert subject_html and body_html
    subject = _parse(subject_html.group(1))
    body = _parse(body_html.group(1))

    assert subject.text == SUBJECT
    assert subject.marks == []
    assert body.text == SOURCE
    for phrase in PHRASES:
        assert phrase in body.marks
    assert all(len(item) >= 2 for item in body.marks)
    assert "<rk>" not in body_html.group(1)
