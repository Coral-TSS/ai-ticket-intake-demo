"""Named lookups the pipeline and the live model both call.

lookup_customer, search_existing_tickets, get_gate_rules, search_knowledge_base.
"""

from __future__ import annotations

import re
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from intake.models import CATEGORIES, CustomerRecord, GateRules

_runtime: ContextVar[dict[str, Any] | None] = ContextVar("intake_tool_runtime", default=None)
_KNOWLEDGE = Path(__file__).resolve().parent / "knowledge"
_TOKEN = re.compile(r"[a-z0-9']+")
_STOP = {
    "a", "an", "the", "and", "or", "to", "of", "for", "on", "in", "at", "is", "it",
    "my", "our", "with", "from", "this", "that", "have", "has", "been", "are", "was",
    "please", "thanks", "thank", "you",
}


def set_tool_runtime(*, customer_db, open_tickets, rules) -> None:
    _runtime.set(
        {
            "customer_db": customer_db,
            "open_tickets": open_tickets,
            "rules": rules,
        }
    )


def runtime() -> dict[str, Any]:
    return _runtime.get() or {}


def load_knowledge_documents() -> list[dict[str, Any]]:
    documents = []
    if not _KNOWLEDGE.is_dir():
        return documents
    for path in sorted(_KNOWLEDGE.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        title = path.stem.replace("-", " ").title()
        for line in text.splitlines():
            if line.startswith("# "):
                title = line[2:].strip()
                break
        passages = []
        heading = title
        buffer: list[str] = []
        for line in text.splitlines():
            if line.startswith("## "):
                if buffer:
                    passages.append({"heading": heading, "text": "\n".join(buffer).strip()})
                heading = line[3:].strip()
                buffer = []
            else:
                buffer.append(line)
        if buffer:
            passages.append({"heading": heading, "text": "\n".join(buffer).strip()})
        documents.append(
            {
                "id": path.stem,
                "title": title,
                "path": str(path.name),
                "passages": [item for item in passages if item["text"]],
            }
        )
    return documents


def _tokens(text: str) -> set[str]:
    return {tok for tok in _TOKEN.findall((text or "").lower()) if tok not in _STOP and len(tok) > 2}


def search_knowledge_base(query: str, limit: int = 3) -> list[dict[str, Any]]:
    """Return the best matching passages. Each item names the document and the excerpt."""
    needed = _tokens(query)
    ranked = []
    for document in load_knowledge_documents():
        for passage in document["passages"]:
            have = _tokens(passage["heading"] + " " + passage["text"])
            if not have or not needed:
                score = 0.0
            else:
                score = len(needed & have) / len(needed)
            if score <= 0:
                continue
            excerpt = passage["text"].strip().replace("\n", " ")
            if len(excerpt) > 280:
                excerpt = excerpt[:277] + "..."
            ranked.append(
                {
                    "document_id": document["id"],
                    "document": document["title"],
                    "path": document["path"],
                    "heading": passage["heading"],
                    "excerpt": excerpt,
                    "score": round(score, 2),
                }
            )
    ranked.sort(key=lambda item: item["score"], reverse=True)
    return ranked[:limit]


def lookup_customer(
    *,
    company_id: str | None = None,
    from_email: str | None = None,
    portal_name: str | None = None,
    customer_db: list[CustomerRecord] | None = None,
) -> dict[str, Any]:
    """First match wins: portal company id, then email domain, then contact email."""
    db = customer_db if customer_db is not None else runtime().get("customer_db") or []
    checked = []
    if company_id:
        checked.append(f"company_id={company_id}")
        for record in db:
            if record.company_id == company_id:
                return {
                    "matched": True,
                    "company_id": record.company_id,
                    "company_name": record.company_name,
                    "contact_name": portal_name or None,
                    "reason": "portal login / company selection",
                    "checked": checked,
                }
    if from_email and "@" in from_email:
        domain = from_email.split("@", 1)[1].lower()
        checked.append(f"domain={domain}")
        for record in db:
            if domain in [item.lower() for item in record.domains]:
                contact = None
                for known, name in record.contact_emails.items():
                    if known.lower() == from_email.lower():
                        contact = name
                        break
                return {
                    "matched": True,
                    "company_id": record.company_id,
                    "company_name": record.company_name,
                    "contact_name": contact,
                    "reason": f"domain={domain}",
                    "checked": checked,
                }
        checked.append(f"contact={from_email}")
        for record in db:
            for known, name in record.contact_emails.items():
                if known.lower() == from_email.lower():
                    return {
                        "matched": True,
                        "company_id": record.company_id,
                        "company_name": record.company_name,
                        "contact_name": name,
                        "reason": f"contact email {from_email}",
                        "checked": checked,
                    }
    return {"matched": False, "checked": checked, "reason": "no directory match"}


def search_existing_tickets(
    *,
    summary: str | None,
    description: str | None,
    company_id: str | None,
    open_tickets=None,
    similarity=None,
) -> dict[str, Any]:
    """Compare one draft with open tickets. Other companies are skipped, not scored."""
    tickets = open_tickets if open_tickets is not None else runtime().get("open_tickets") or []
    compared = []
    best = None
    best_score = 0.0
    for ticket in tickets:
        if getattr(ticket, "company_id", None) != company_id:
            compared.append(f"{ticket.id} skipped (company {ticket.company_id})")
            continue
        if similarity is None:
            score = _overlap(summary, description, ticket.summary, ticket.description)
        else:
            score = float(similarity(summary, description, ticket.summary, ticket.description))
        compared.append(f"{ticket.id} · {ticket.summary} · similarity {score:.2f}")
        if score > best_score:
            best = ticket
            best_score = score
    return {
        "best_ticket_id": getattr(best, "id", None),
        "best_summary": getattr(best, "summary", None),
        "best_score": best_score,
        "compared": compared,
    }


def get_gate_rules(rules: GateRules | None = None) -> list[dict[str, Any]]:
    chosen = rules if rules is not None else runtime().get("rules")
    if chosen is None:
        return []
    return [
        {"id": rule.id, "type": rule.type, "value": rule.value}
        for rule in chosen.gates
    ]


def dispatch_tool(name: str, arguments: dict[str, Any] | None) -> dict[str, Any]:
    """Run one model-requested tool. Unknown names return an error, not a guess."""
    args = arguments or {}
    if name == "lookup_customer":
        return lookup_customer(
            company_id=args.get("company_id"),
            from_email=args.get("from_email"),
            portal_name=args.get("portal_name"),
        )
    if name == "search_existing_tickets":
        return search_existing_tickets(
            summary=args.get("summary"),
            description=args.get("description"),
            company_id=args.get("company_id"),
        )
    if name == "get_gate_rules":
        return {"rules": get_gate_rules()}
    if name == "search_knowledge_base":
        return {"passages": search_knowledge_base(args.get("query") or "")}
    if name == "list_categories":
        return {"categories": list(CATEGORIES)}
    return {"error": f"unknown tool {name}"}


def _overlap(summary, description, other_summary, other_description) -> float:
    left = _tokens(f"{summary or ''} {description or ''}")
    right = _tokens(f"{other_summary or ''} {other_description or ''}")
    if not left or not right:
        return 0.0
    return round(len(left & right) / len(left | right), 2)


TOOL_SPECS = [
    {
        "type": "function",
        "function": {
            "name": "lookup_customer",
            "description": "Match the sender to the MSP customer directory. Do not invent a company.",
            "parameters": {
                "type": "object",
                "properties": {
                    "company_id": {"type": "string"},
                    "from_email": {"type": "string"},
                    "portal_name": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_existing_tickets",
            "description": "Compare this request with open tickets for the same company.",
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {"type": "string"},
                    "description": {"type": "string"},
                    "company_id": {"type": "string"},
                },
                "required": ["company_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_gate_rules",
            "description": "Read the MSP auto-submit rules.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_knowledge_base",
            "description": "Read MSP knowledge passages for category, priority, VPN, or printers.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
]
