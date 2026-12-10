"""Seed data for the Acme IT demo (spec section 2.1)."""

from __future__ import annotations

from intake.models import (
    CustomerRecord,
    GateRule,
    GateRules,
    MockExistingTicket,
)

SCENARIO_A_SUBJECT = "Outlook cannot send or receive emails"
SCENARIO_A_BODY = (
    "Since 9 AM today, Outlook on my laptop cannot send or receive emails. "
    "New messages stay in the Outbox, and the inbox has not updated since then. "
    "Two other people on my team in Sales have the same problem. "
    "Please help as soon as possible."
)

SCENARIO_B_SUBJECT = "printer issue again"
SCENARIO_B_BODY = (
    "Something is broken with the printer again, please fix asap.\nThanks, Alex"
)

SCENARIO_C_SUBJECT = "Re: VPN"
SCENARIO_C_BODY = (
    "Following up on the VPN drops from this morning. Right now the whole "
    "Finance team cannot connect at all, and it has already lasted two hours."
)

UNRELATED_SUBJECT = "Team lunch Friday"
UNRELATED_BODY = "Please join us for lunch at noon, no IT issue."

PORTAL_USER = {
    "name": "Jane Chen",
    "email": "jane.chen@contoso.com",
    "company_id": "co_contoso",
}


def default_customer_db() -> list[CustomerRecord]:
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


def default_open_tickets() -> list[MockExistingTicket]:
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


def default_rules() -> GateRules:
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


COMPANY_IDS = {
    "Contoso Retail": "co_contoso",
    "Northwind Traders": "co_northwind",
}
