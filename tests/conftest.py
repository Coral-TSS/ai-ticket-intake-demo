"""Shared fixtures: MSP, customers, open tickets, and the three demo scenarios."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from intake.models import (
    CustomerRecord,
    DraftTicket,
    FieldSuggestion,
    GateRule,
    GateRules,
    IntakeEvent,
    MockExistingTicket,
    PortalUser,
)


@pytest.fixture
def acme_gate_rules() -> GateRules:
    return GateRules(
        msp_id="acme",
        gates=[
            GateRule(id="g_conf", type="min_confidence", value=0.85),
            GateRule(id="g_cat", type="forbid_category", value=["Security Incident"]),
            GateRule(id="g_comp", type="must_complete", value=True),
            GateRule(id="g_dup", type="no_unresolved_duplicate", value=True),
            GateRule(id="g_cust", type="customer_matched", value=True),
        ],
        defaults={"board": "Service Desk", "status": "New"},
    )


@pytest.fixture
def customer_db() -> list[CustomerRecord]:
    return [
        CustomerRecord(
            company_id="co_contoso",
            company_name="Contoso Retail",
            domains=["contoso.com"],
            contact_emails={
                "jane.chen@contoso.com": "Jane Chen",
                "alex@contoso.com": "Alex",
            },
        ),
        CustomerRecord(
            company_id="co_northwind",
            company_name="Northwind Traders",
            domains=["northwind.com"],
            contact_emails={},
        ),
    ]


@pytest.fixture
def open_tickets() -> list[MockExistingTicket]:
    return [
        MockExistingTicket(
            id="TKT-1042",
            company_id="co_contoso",
            summary="VPN drops every few minutes",
            description="Finance VPN instability since morning",
            category="Network / VPN",
            priority="High",
            status="In Progress",
            source="portal",
            contact_email="jane.chen@contoso.com",
        )
    ]


@pytest.fixture
def scenario_a_input() -> dict[str, Any]:
    return {
        "channel": "portal",
        "subject": "Outlook cannot send or receive emails",
        "body": (
            "Since 9 AM today, Outlook on my laptop cannot send or receive emails. "
            "New messages stay in the Outbox, and the inbox has not updated since then. "
            "Two other people on my team in Sales have the same problem. "
            "Please help as soon as possible."
        ),
        "user": {
            "name": "Jane Chen",
            "email": "jane.chen@contoso.com",
            "company_id": "co_contoso",
        },
    }


@pytest.fixture
def scenario_b_input() -> dict[str, Any]:
    return {
        "channel": "email",
        "from": "alex@contoso.com",
        "subject": "printer issue again",
        "body": "Something is broken with the printer again, please fix asap.\nThanks, Alex",
    }


@pytest.fixture
def scenario_c_input() -> dict[str, Any]:
    return {
        "channel": "email",
        "from": "jane.chen@contoso.com",
        "subject": "Re: VPN",
        "body": (
            "Following up on the VPN drops from this morning. Right now the whole "
            "Finance team cannot connect at all, and it has already lasted two hours."
        ),
    }


def _fs(value, confidence, evidence=None) -> FieldSuggestion:
    return FieldSuggestion(
        value=value, confidence=confidence, evidence=list(evidence or [])
    )


@pytest.fixture
def scenario_a_fields() -> dict[str, FieldSuggestion]:
    """Scenario A fields. Overall confidence is the minimum nonzero value, 0.86."""
    return {
        "summary": _fs(
            "Outlook cannot send or receive emails for Sales team",
            0.92,
            ["Outlook … cannot send or receive emails", "Sales"],
        ),
        "description": _fs(
            "Since 9 AM today, Outlook on my laptop cannot send or receive emails. "
            "New messages stay in the Outbox, and the inbox has not updated since then. "
            "Two other people on my team in Sales have the same problem. "
            "Please help as soon as possible.",
            0.90,
            ["full body"],
        ),
        "company": _fs("Contoso Retail", 0.98, ["portal login"]),
        "priority": _fs(
            "Medium",
            0.86,
            ["as soon as possible", "Two other people"],
        ),
        "category": _fs("Email / M365", 0.91, ["Outlook cannot send or receive emails"]),
        "source": _fs("portal", 1.0, ["channel=portal"]),
        "contact": _fs("Jane Chen", 0.95, ["portal user"]),
        "device": _fs(None, 0.0, []),
        # Impact is unknown in scenario A. Confidence 0 is excluded from
        # min-nonzero, so overall stays 0.86 (priority) and can auto-submit.
        # This is not the 0.80 "Sales team / multiple users" value; that figure
        # is only used by the separate min-nonzero unit test.
        "impact": _fs(None, 0.0, []),
    }


@pytest.fixture
def scenario_b_fields() -> dict[str, FieldSuggestion]:
    return {
        "summary": _fs(
            "Printer issue reported (details unclear)",
            0.62,
            ["printer issue"],
        ),
        "description": _fs(
            "Something is broken with the printer again, please fix asap.",
            0.55,
            ["raw body"],
        ),
        "company": _fs("Contoso Retail", 0.86, ["domain=contoso.com"]),
        "priority": _fs("Medium", 0.55, ["asap"]),
        "category": _fs("Software / Application", 0.48, ["printer issue"]),
        "source": _fs("email", 1.0, ["channel=email"]),
        "contact": _fs("Alex", 0.50, ["signature Alex"]),
        "device": _fs(None, 0.0, []),
        "impact": _fs(None, 0.0, []),
    }


@pytest.fixture
def draft_from_fields(scenario_a_fields):
    def _make(
        fields: dict[str, FieldSuggestion] | None = None,
        *,
        company_id: str = "co_contoso",
        overall: float | None = None,
        **kwargs,
    ) -> DraftTicket:
        f = fields or scenario_a_fields
        nonzero = [x.confidence for x in f.values() if x.confidence and x.confidence > 0]
        oc = overall if overall is not None else (min(nonzero) if nonzero else 0.0)
        base = dict(
            draft_id="dft_test",
            event_id="evt_test",
            msp_id="acme",
            fields=f,
            overall_confidence=oc,
            company_id=company_id,
            complete=True,
            status="analyzing",
        )
        base.update(kwargs)
        return DraftTicket(**base)

    return _make


@pytest.fixture
def portal_event() -> IntakeEvent:
    return IntakeEvent(
        event_id="evt_portal",
        msp_id="acme",
        source="portal",
        received_at=datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc),
        raw_subject="Outlook cannot send or receive emails",
        raw_body=(
            "Since 9 AM today, Outlook on my laptop cannot send or receive emails. "
            "New messages stay in the Outbox, and the inbox has not updated since then. "
            "Two other people on my team in Sales have the same problem. "
            "Please help as soon as possible."
        ),
        ack_sent=True,
        portal_user=PortalUser(
            name="Jane Chen",
            email="jane.chen@contoso.com",
            company_id="co_contoso",
        ),
    )


@pytest.fixture
def email_event_b(scenario_b_input) -> IntakeEvent:
    return IntakeEvent(
        event_id="evt_b",
        msp_id="acme",
        source="email",
        received_at=datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc),
        raw_subject=scenario_b_input["subject"],
        raw_body=scenario_b_input["body"].replace("\n", " ").strip(),
        ack_sent=True,
        from_email="alex@contoso.com",
    )


@pytest.fixture(autouse=True)
def tests_never_call_a_real_llm(monkeypatch):
    """The suite must stay deterministic and offline."""
    monkeypatch.setenv("LLM_PROVIDER", "stub")
    monkeypatch.setenv("INTAKE_DISABLE_NETWORK", "1")
    monkeypatch.delenv("LLM_API_KEY", raising=False)
