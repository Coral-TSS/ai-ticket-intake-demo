"""Processing trace, named tools, and knowledge retrieval. Stub only."""

from __future__ import annotations

from intake.pipeline import run_intake_pipeline
from intake.tools import get_gate_rules, lookup_customer, search_knowledge_base


def test_scenario_a_trace_names_tools_and_documents(
    scenario_a_input, customer_db, open_tickets, acme_gate_rules
):
    result = run_intake_pipeline(
        scenario_a_input,
        customer_db=customer_db,
        open_tickets=open_tickets,
        rules=acme_gate_rules,
    )
    draft = result["draft"]
    names = [step["step"] for step in draft.trace]
    assert names[:6] == [
        "Receive and preprocess",
        "Relevance check",
        "Structuring",
        "Customer validation",
        "Duplicate check",
        "Completeness analysis",
    ]
    assert "Knowledge retrieval" in names
    assert "Category and priority suggestion" in names
    assert "Gate evaluation" in names
    assert "Secondary review" in names
    assert "PSA write" in names
    tools = [step.get("tool") for step in draft.trace]
    assert "lookup_customer" in tools
    assert "search_existing_tickets" in tools
    assert "search_knowledge_base" in tools
    assert "get_gate_rules" in tools
    customer = next(step for step in draft.trace if step["tool"] == "lookup_customer")
    assert any("Contoso Retail" in line for line in customer["data_read"])
    assert customer["source"] == "lookup"
    knowledge = next(step for step in draft.trace if step["step"] == "Knowledge retrieval")
    assert any("Category taxonomy" in line or "category-taxonomy" in line for line in knowledge["data_read"])
    assert draft.citations
    assert draft.citations[0]["document"]


def test_unrelated_trace_stops_at_relevance(scenario_a_input, customer_db, open_tickets, acme_gate_rules):
    from intake.trace import begin_trace, end_trace

    steps, token = begin_trace()
    try:
        result = run_intake_pipeline(
            {
                "channel": "email",
                "from": "jane.chen@contoso.com",
                "subject": "Team lunch Friday",
                "body": "Please join us for lunch at noon, no IT issue.",
            },
            customer_db=customer_db,
            open_tickets=open_tickets,
            rules=acme_gate_rules,
            deps={"relevance_model": lambda text: 0.1},
        )
    finally:
        end_trace(token)
    assert result == {"status": "invalid", "reason": "not_ticket_related"}
    assert [step["step"] for step in steps] == ["Receive and preprocess", "Relevance check"]
    assert steps[1]["confidence"] == 0.1
    assert steps[1]["outcome"] == "Not an IT support request"


def test_lookup_customer_reads_directory(customer_db):
    found = lookup_customer(from_email="alex@contoso.com", customer_db=customer_db)
    assert found["matched"] is True
    assert found["company_name"] == "Contoso Retail"
    assert "domain=contoso.com" in found["checked"]
    missed = lookup_customer(from_email="person@unknown.example", customer_db=customer_db)
    assert missed["matched"] is False


def test_knowledge_retrieval_cites_printer_and_vpn():
    printer = search_knowledge_base("the printer is broken and offline")
    assert printer
    assert any("printer" in item["document"].lower() or "printer" in item["excerpt"].lower() for item in printer)
    vpn = search_knowledge_base("VPN drops and the Finance team cannot connect")
    assert any("vpn" in item["document"].lower() or "VPN" in item["excerpt"] for item in vpn)


def test_gate_rules_tool_lists_ids(acme_gate_rules):
    rules = get_gate_rules(acme_gate_rules)
    assert [rule["id"] for rule in rules] == ["g_conf", "g_cat", "g_comp", "g_dup", "g_cust"]
