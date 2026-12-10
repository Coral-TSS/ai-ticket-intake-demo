"""Click-through of scenarios A, B, and C against the English pages."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from intake.ai.stub import StubProvider
from intake.demo_data import (
    SCENARIO_A_BODY,
    SCENARIO_A_SUBJECT,
    SCENARIO_B_BODY,
    SCENARIO_B_SUBJECT,
    SCENARIO_C_BODY,
    SCENARIO_C_SUBJECT,
    UNRELATED_BODY,
    UNRELATED_SUBJECT,
)
from intake.store import Store
from intake.web import create_app


@pytest.fixture
def client(tmp_path):
    store = Store(persist_path=str(tmp_path / "store.json"))
    app = create_app(store=store, provider=StubProvider())
    return TestClient(app)


def _draft_id(html: str) -> str:
    match = re.search(r"/drafts/(dft_[0-9a-f]+)", html)
    assert match, html
    return match.group(1)


def test_home_page_is_english(client):
    page = client.get("/")
    assert page.status_code == 200
    assert "Customer portal" in page.text
    assert "Jane Chen" in page.text
    assert "Contoso Retail" in page.text
    assert "Load scenario" not in page.text
    inbox = client.get("/inbox")
    assert "Import message" in inbox.text
    assert "Load scenario" not in inbox.text


def test_scenario_a_ack_then_ticket_created(client):
    page = client.post(
        "/submit",
        data={"subject": SCENARIO_A_SUBJECT, "body": SCENARIO_A_BODY},
    )
    assert page.status_code == 200
    assert page.text.index("We received your feedback") < page.text.index("Ticket created")
    assert "PSA-2001" in page.text
    assert "Service Desk" in page.text
    assert "Email / M365" in page.text
    assert "Automatic" in page.text
    kinds = [kind for kind, _ in client.app.state.store.customer_events]
    assert kinds.index("ack") < kinds.index("created")
    queue = client.get("/queue")
    assert "No drafts are waiting for review." in queue.text
    draft_id = _draft_id(page.text)
    analysis = client.get(f"/drafts/{draft_id}")
    assert "0.86" in analysis.text
    assert "Outlook cannot send or receive emails for Sales team" in analysis.text
    assert "Evidence" in analysis.text
    assert "Automatic checks" in analysis.text
    assert "Why this did not auto-submit" not in analysis.text
    assert "customer directory: co_contoso Contoso Retail" in analysis.text
    assert "0.98" in analysis.text
    assert "0.95" in analysis.text
    assert "0.92" in analysis.text
    assert "Confirm submit" not in analysis.text
    assert "Processing trace" in analysis.text
    assert "lookup_customer" in analysis.text
    assert "search_knowledge_base" in analysis.text
    assert "Category taxonomy" in analysis.text


def test_scenario_b_missing_info_then_corrected_category(client):
    page = client.post(
        "/email",
        data={
            "sender": "alex@contoso.com",
            "subject": SCENARIO_B_SUBJECT,
            "body": SCENARIO_B_BODY,
        },
    )
    assert "We received your feedback" in page.text
    assert "Ticket created" not in page.text
    draft_id = _draft_id(page.text)
    queue = client.get("/queue")
    assert "Missing fields" in queue.text
    assert "Low confidence" in queue.text
    detail = client.get(f"/drafts/{draft_id}")
    assert "0.48" in detail.text
    assert "0.86" in detail.text
    assert "0.50" in detail.text
    assert "0.62" in detail.text
    assert "Software / Application" in detail.text
    assert "Low confidence category" in queue.text
    assert "Which printer / location" in detail.text
    assert "Device" in detail.text
    submitted = client.post(
        f"/drafts/{draft_id}/action",
        data={
            "action": "submit",
            "field_category": "Hardware / Printer",
            "field_device": "3F-HP-402",
        },
    )
    assert submitted.text.index("We received your feedback") < submitted.text.index("Ticket created")
    assert "Hardware / Printer" in submitted.text
    assert "3F-HP-402" in submitted.text
    assert "Human review" in submitted.text
    analysis = client.get(f"/drafts/{draft_id}")
    assert "agent_edit" in analysis.text


def test_scenario_c_duplicate_attach(client):
    page = client.post(
        "/email",
        data={
            "sender": "jane.chen@contoso.com",
            "subject": SCENARIO_C_SUBJECT,
            "body": SCENARIO_C_BODY,
        },
    )
    assert "Ticket created" not in page.text
    draft_id = _draft_id(page.text)
    queue = client.get("/queue")
    assert "Possible duplicate" in queue.text
    detail = client.get(f"/drafts/{draft_id}")
    assert "TKT-1042" in detail.text
    assert "0.91" in detail.text
    assert "Same-source follow-up" in detail.text
    assert "Confirm attach" in detail.text
    assert "Create new anyway" in detail.text
    assert "Ignore" in detail.text
    assert "Confirm submit" not in detail.text
    attached = client.post(f"/drafts/{draft_id}/action", data={"action": "attach"})
    assert "Update attached to TKT-1042" in attached.text
    assert "No new ticket was created" in attached.text
    assert "Ticket created" not in attached.text
    assert "Finance" in attached.text
    assert len(client.app.state.store.psa.notes["TKT-1042"]) == 1


def test_confirm_submit_cannot_bypass_an_open_duplicate(client):
    page = client.post(
        "/email",
        data={
            "sender": "jane.chen@contoso.com",
            "subject": SCENARIO_C_SUBJECT,
            "body": SCENARIO_C_BODY,
        },
    )
    draft_id = _draft_id(page.text)
    forced = client.post(f"/drafts/{draft_id}/action", data={"action": "submit"})
    assert "Ticket created" not in forced.text
    assert "still matches an open ticket" in forced.text
    assert "PSA-2001" not in client.app.state.store.psa.tickets
    draft = client.app.state.store.drafts[draft_id]
    assert draft.duplicate is not None
    assert draft.status == "pending_review"


def test_create_new_requires_second_confirmation(client):
    page = client.post(
        "/email",
        data={
            "sender": "jane.chen@contoso.com",
            "subject": SCENARIO_C_SUBJECT,
            "body": SCENARIO_C_BODY,
        },
    )
    draft_id = _draft_id(page.text)
    first = client.post(f"/drafts/{draft_id}/action", data={"action": "create_new"})
    assert "Confirm create new" in first.text
    assert "Create a new ticket anyway?" in first.text
    assert "Confirm submit" not in first.text
    assert "Ticket created" not in first.text
    assert "PSA-2001" not in client.app.state.store.psa.tickets
    second = client.post(
        f"/drafts/{draft_id}/action",
        data={"action": "create_new", "confirmed": "yes"},
    )
    assert "Ticket created" in second.text
    assert "PSA-2001" in second.text
    draft = client.app.state.store.drafts[draft_id]
    assert draft.duplicate is None


def test_ignore_sets_rejected_and_shows_ignored(client):
    page = client.post(
        "/email",
        data={
            "sender": "jane.chen@contoso.com",
            "subject": SCENARIO_C_SUBJECT,
            "body": SCENARIO_C_BODY,
        },
    )
    draft_id = _draft_id(page.text)
    ignored = client.post(f"/drafts/{draft_id}/action", data={"action": "ignore"})
    assert "Ignored" in ignored.text
    assert "No ticket was created" in ignored.text
    assert "Ticket created" not in ignored.text
    assert client.app.state.store.drafts[draft_id].status == "rejected"


def test_unrelated_email_gets_ack_and_no_ticket(client):
    page = client.post(
        "/email",
        data={
            "sender": "jane.chen@contoso.com",
            "subject": UNRELATED_SUBJECT,
            "body": UNRELATED_BODY,
        },
    )
    assert "We received your feedback" in page.text
    assert "No ticket was opened" in page.text
    assert "Ticket created" not in page.text
    assert client.app.state.store.drafts == {}


def test_store_round_trip_keeps_scenario_a(client, tmp_path):
    client.post(
        "/submit",
        data={"subject": SCENARIO_A_SUBJECT, "body": SCENARIO_A_BODY},
    )
    path = client.app.state.store.persist_path
    reloaded = Store(persist_path=path)
    draft = next(iter(reloaded.drafts.values()))
    assert draft.fields["summary"].value == "Outlook cannot send or receive emails for Sales team"
    assert draft.fields["impact"].value is None
    assert draft.psa_ticket_id == "PSA-2001"
    assert reloaded.psa.tickets["PSA-2001"]["board"] == "Service Desk"
