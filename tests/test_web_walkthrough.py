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
    assert "not an open ticket" not in detail.text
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


FINANCE_SUBJECT = "Finance shared drive will not open"
FINANCE_BODY = (
    "Since 8:30 AM today, the Finance shared drive will not open on my laptop. "
    "I get an access denied message. Three people on the Finance team see the same error. "
    "We need those files for a client report this afternoon. Please help."
)


def _submit_finance_portal(client):
    return client.post(
        "/submit",
        data={"subject": FINANCE_SUBJECT, "body": FINANCE_BODY},
        follow_redirects=True,
    )


def _submit_finance_email(client):
    return client.post(
        "/email",
        data={
            "sender": "jane.chen@contoso.com",
            "subject": FINANCE_SUBJECT,
            "body": FINANCE_BODY,
        },
        follow_redirects=True,
    )


def test_email_flags_an_earlier_pending_portal_request(client):
    """Portal stays in review; the same email is a duplicate of that draft."""
    first = _submit_finance_portal(client)
    assert "Ticket created" not in first.text
    assert "Waiting for review" in first.text
    portal_id = _draft_id(first.text)
    portal = client.app.state.store.drafts[portal_id]
    assert portal.status == "pending_review"
    assert portal.psa_ticket_id is None
    assert portal.duplicate is None
    portal_page = client.get(f"/drafts/{portal_id}")
    assert "<mark>Finance shared drive will not open</mark>" in portal_page.text
    assert "Possible duplicate" not in portal_page.text

    second = _submit_finance_email(client)
    assert "Ticket created" not in second.text
    assert "Waiting for review" in second.text
    email_id = _draft_id(second.text)
    assert email_id != portal_id
    email_draft = client.app.state.store.drafts[email_id]
    assert email_draft.status == "pending_review"
    assert email_draft.duplicate is not None
    assert email_draft.duplicate.target_kind == "pending_draft"
    assert email_draft.duplicate.target_ticket_id == portal_id
    assert email_draft.duplicate.similarity >= 0.80

    queue = client.get("/queue")
    assert "Possible duplicate" in queue.text
    detail = client.get(f"/drafts/{email_id}")
    assert "Possible duplicate" in detail.text
    assert "not an open ticket" in detail.text
    assert portal_id in detail.text
    assert FINANCE_SUBJECT in detail.text
    assert "Earlier request: Customer portal from Jane Chen (jane.chen@contoso.com)" in detail.text
    assert "Current status: Pending review" in detail.text
    assert "Open the earlier request" in detail.text
    assert f'href="/drafts/{portal_id}"' in detail.text
    assert "There is no ticket to attach this to" in detail.text
    assert "Confirm attach" not in detail.text
    assert "Create new anyway" in detail.text
    assert "Ignore" in detail.text
    assert "Confirm submit" not in detail.text
    assert "A possible duplicate has not been resolved" in detail.text
    assert "Email from jane.chen@contoso.com" in detail.text
    step = next(item for item in email_draft.trace if item["step"] == "Duplicate check")
    assert any(
        line.startswith("pending draft ") and portal_id in line for line in step["data_read"]
    )
    assert any("TKT-1042" in line for line in step["data_read"])
    assert all(email_id not in line for line in step["data_read"])

    forced = client.post(f"/drafts/{email_id}/action", data={"action": "attach"})
    assert "cannot be attached to a ticket" in forced.text
    assert "Possible duplicate" in forced.text
    assert "Ticket created" not in forced.text
    assert "PSA-2001" not in client.app.state.store.psa.tickets
    assert portal_id not in client.app.state.store.psa.tickets
    assert client.app.state.store.drafts[email_id].duplicate is not None
    assert client.app.state.store.drafts[email_id].status == "pending_review"
    assert client.app.state.store.drafts[portal_id].status == "pending_review"


def test_pending_draft_duplicate_can_be_ignored_or_created_new(client):
    _submit_finance_portal(client)
    page = _submit_finance_email(client)
    email_id = _draft_id(page.text)
    blocked = client.post(f"/drafts/{email_id}/action", data={"action": "submit"})
    assert "waiting for review" in blocked.text
    assert "Ticket created" not in blocked.text
    assert "PSA-2001" not in client.app.state.store.psa.tickets

    ignored = client.post(f"/drafts/{email_id}/action", data={"action": "ignore"})
    assert "Ignored" in ignored.text
    assert "No ticket was created" in ignored.text
    assert client.app.state.store.drafts[email_id].status == "rejected"
    assert "PSA-2001" not in client.app.state.store.psa.tickets

    again = _submit_finance_email(client)
    fresh_id = _draft_id(again.text)
    first = client.post(f"/drafts/{fresh_id}/action", data={"action": "create_new"})
    assert "Create a new ticket anyway?" in first.text
    assert "stays in the queue" in first.text
    assert "Confirm attach" not in first.text
    assert "Ticket created" not in first.text
    second = client.post(
        f"/drafts/{fresh_id}/action",
        data={"action": "create_new", "confirmed": "yes"},
    )
    assert "Ticket created" in second.text
    assert "PSA-2001" in second.text
    assert client.app.state.store.drafts[fresh_id].duplicate is None


def test_open_ticket_duplicate_still_offers_attach_beside_a_pending_draft(client):
    _submit_finance_portal(client)
    page = client.post(
        "/email",
        data={
            "sender": "jane.chen@contoso.com",
            "subject": SCENARIO_C_SUBJECT,
            "body": SCENARIO_C_BODY,
        },
    )
    draft_id = _draft_id(page.text)
    draft = client.app.state.store.drafts[draft_id]
    assert draft.duplicate is not None
    assert draft.duplicate.target_kind == "ticket"
    assert draft.duplicate.target_ticket_id == "TKT-1042"
    detail = client.get(f"/drafts/{draft_id}")
    assert "TKT-1042" in detail.text
    assert "Confirm attach" in detail.text
    assert "not an open ticket" not in detail.text
    attached = client.post(f"/drafts/{draft_id}/action", data={"action": "attach"})
    assert "Update attached to TKT-1042" in attached.text
    assert "Ticket created" not in attached.text
    assert len(client.app.state.store.psa.notes["TKT-1042"]) == 1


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
