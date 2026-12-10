"""Four-page demo: customer submit, pending queue, draft detail, mock PSA."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape

from intake.ai.provider import get_provider
from intake.demo_data import (
    PORTAL_USER,
    SCENARIO_A_BODY,
    SCENARIO_A_SUBJECT,
    SCENARIO_B_BODY,
    SCENARIO_B_SUBJECT,
    SCENARIO_C_BODY,
    SCENARIO_C_SUBJECT,
    UNRELATED_BODY,
    UNRELATED_SUBJECT,
)
from intake.models import CATEGORIES, PRIORITIES, P0_REQUIRED
from intake.pipeline import (
    AgentActionError,
    apply_agent_action,
    run_intake_pipeline,
    submit_to_mock_psa,
)
from intake.trace import begin_trace, end_trace
from intake.store import Store

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

FIELD_LABELS = {
    "summary": "Summary",
    "description": "Description",
    "company": "Company",
    "priority": "Priority",
    "category": "Category",
    "source": "Source",
    "contact": "Contact",
    "device": "Device",
    "impact": "Impact",
}
EDITABLE_FIELDS = [
    "summary",
    "description",
    "company",
    "priority",
    "category",
    "contact",
    "device",
    "impact",
]
GATE_REASONS = {
    "g_conf": "Overall confidence is below 0.85",
    "g_cat": "Security Incident cannot be submitted automatically",
    "g_comp": "Required information is incomplete or unclear",
    "g_dup": "A possible duplicate has not been resolved",
    "g_cust": "The sender is not a matched customer",
    "all_gates_passed": "All automatic checks passed",
    "secondary_review_ok": "Secondary review passed",
}
DUP_TYPES = {
    "same_source_followup": "Same-source follow-up",
    "multi_source": "Multiple sources",
}
DUP_ACTIONS = {
    "attach": "Attach to the existing ticket",
    "ignore": "Ignore (no new information)",
    "create_new": "Create a new ticket",
}
SAMPLES = {
    "a": {
        "panel": "portal",
        "subject": SCENARIO_A_SUBJECT,
        "body": SCENARIO_A_BODY,
    },
    "b": {
        "panel": "email",
        "from": "alex@contoso.com",
        "subject": SCENARIO_B_SUBJECT,
        "body": SCENARIO_B_BODY,
    },
    "c": {
        "panel": "email",
        "from": "jane.chen@contoso.com",
        "subject": SCENARIO_C_SUBJECT,
        "body": SCENARIO_C_BODY,
    },
    "unrelated": {
        "panel": "email",
        "from": "jane.chen@contoso.com",
        "subject": UNRELATED_SUBJECT,
        "body": UNRELATED_BODY,
    },
}


def duplicate_action_text(duplicate) -> str:
    """English label for the suggested duplicate action.

    Attach is only meaningful for an open ticket. A pending draft has no
    ticket to attach to, so the label tells the reviewer what to do instead.
    """
    if duplicate is None:
        return ""
    if getattr(duplicate, "target_kind", "ticket") == "pending_draft":
        if duplicate.has_new_info:
            return (
                "Review the earlier request. This message may add detail, "
                "and it cannot be attached until that request is a ticket."
            )
        return "Ignore this submission. The earlier request already covers it."
    return DUP_ACTIONS.get(duplicate.action, "")


def earlier_pending_request(store: Store, duplicate) -> dict | None:
    """Describe the pending draft a duplicate points at, for the review page."""
    if duplicate is None or getattr(duplicate, "target_kind", "ticket") != "pending_draft":
        return None
    target = store.drafts.get(duplicate.target_ticket_id)
    summary = (getattr(duplicate, "target_summary", None) or "").strip() or "Earlier request"
    channel = "Pending review"
    who = ""
    when = ""
    status = "no longer in the queue"
    found = target is not None
    if target is not None:
        field = target.fields.get("summary") if target.fields else None
        if field is not None and field.value:
            summary = field.value
        if getattr(target, "source_channel", None) == "email":
            channel = "Email intake"
            who = getattr(target, "source_from", None) or "unknown sender"
        else:
            channel = "Customer portal"
            name = getattr(target, "portal_user_name", None) or "signed-in user"
            email = getattr(target, "portal_user_email", None)
            who = f"{name} ({email})" if email else name
        received = getattr(target, "received_at", None)
        if hasattr(received, "strftime"):
            when = received.strftime("%Y-%m-%d %H:%M UTC")
        status = status_label(target)
    return {
        "id": duplicate.target_ticket_id,
        "summary": summary,
        "channel": channel,
        "who": who,
        "when": when,
        "status": status,
        "found": found,
    }


def explain_reason(code: str) -> str:
    if code in GATE_REASONS:
        return GATE_REASONS[code]
    if ":" in code:
        field_name, kind = code.split(":", 1)
        label = FIELD_LABELS.get(field_name, field_name.replace("_", " ").capitalize())
        return {
            "empty": f"{label} is empty",
            "no_evidence": f"{label} has no source evidence",
            "low_confidence": f"{label} confidence is below 0.70",
        }.get(kind, code)
    return code


def badges_for(draft) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    if (not draft.complete) or ("incomplete" in draft.flags):
        items.append(("missing", "Missing fields"))
    if draft.duplicate is not None or "duplicate_candidate" in draft.flags:
        items.append(("duplicate", "Possible duplicate"))
    category = draft.fields["category"].confidence
    priority = draft.fields["priority"].confidence
    low = (
        "unclear_issue_or_category" in draft.flags
        or category < 0.60
        or priority < 0.60
        or draft.overall_confidence < 0.85
    )
    if category < 0.60:
        items.append(("low", "Low confidence category"))
    elif low:
        items.append(("low", "Low confidence"))
    if draft.psa_error or "psa_failed" in draft.flags:
        items.append(("error", "PSA error"))
    return items


def status_label(draft) -> str:
    if draft.status == "rejected" and "ignored" in draft.flags:
        return "Ignored"
    return {
        "pending_review": "Pending review",
        "submitted": "Submitted",
        "attached": "Attached",
        "rejected": "Rejected",
        "invalid": "Not a ticket",
        "analyzing": "Analyzing",
    }.get(draft.status, draft.status)


# A one-character quote matches letters inside a <mark> tag. Skipping those
# quotes keeps the highlight on the message text.
_MIN_HIGHLIGHT_QUOTE_LENGTH = 2


def highlight(source: str, quotes: list[str]) -> Markup:
    """Escape the message and wrap phrase-length evidence in mark tags.

    Spans are taken from the source text, longest phrase first. The tags are
    added only after the match, so a later quote cannot rewrite them.
    """
    text = source or ""
    spans = _highlight_spans(text, _highlight_needles(quotes))
    parts: list[str] = []
    cursor = 0
    for start, end in spans:
        parts.append(str(escape(text[cursor:start])))
        parts.append(f"<mark>{escape(text[start:end])}</mark>")
        cursor = end
    parts.append(str(escape(text[cursor:])))
    return Markup("".join(parts))


def _highlight_needles(quotes: list[str]) -> list[str]:
    kept: list[str] = []
    seen: set[str] = set()
    for quote in quotes:
        if not isinstance(quote, str) or quote in seen or quote == "agent_edit":
            continue
        if len(quote.strip()) < _MIN_HIGHLIGHT_QUOTE_LENGTH:
            continue
        seen.add(quote)
        kept.append(quote)
    kept.sort(key=lambda quote: (-len(quote), quote))
    return kept


def _highlight_spans(text: str, needles: list[str]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for needle in needles:
        start_at = 0
        while True:
            found = text.find(needle, start_at)
            if found < 0:
                break
            end = found + len(needle)
            if any(found < span_end and end > span_start for span_start, span_end in spans):
                start_at = found + 1
                continue
            spans.append((found, end))
            start_at = end
    spans.sort()
    return spans


def evidence_quotes(draft) -> list[str]:
    quotes: list[str] = []
    for field in draft.fields.values():
        for item in field.evidence or []:
            if item and item != "agent_edit" and not item.startswith("channel="):
                quotes.append(item)
    return quotes


def create_app(store: Store | None = None, provider=None) -> FastAPI:
    app = FastAPI(title="AI Ticket Intake")
    app.state.store = store or Store(persist_path=os.getenv("INTAKE_STORE_PATH", "data/intake-store.json"))
    app.state.provider = provider or get_provider()
    static_dir = BASE_DIR / "static"
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    def ctx(request: Request, **extra):
        base = {
            "request": request,
            "provider_label": app.state.provider.label,
        "provider_notice": getattr(app.state.provider, "fallback_reason", None),
            "field_labels": FIELD_LABELS,
            "categories": CATEGORIES,
            "priorities": PRIORITIES,
            "p0": P0_REQUIRED,
        }
        base.update(extra)
        return base

    def run(payload: dict) -> dict:
        store_obj: Store = app.state.store
        provider_obj = app.state.provider
        store_obj.psa.next_path = "Automatic"
        steps, token = begin_trace()
        try:
            result = run_intake_pipeline(
            payload,
            customer_db=None,
            open_tickets=store_obj.open_tickets(),
            pending_drafts=store_obj.pending_drafts(),
            rules=None,
            deps={
                "provider": provider_obj,
                "relevance_model": provider_obj.relevance,
                "top_keywords": provider_obj.top_keywords,
                "extract_field": provider_obj.extract_field,
                "similarity": provider_obj.similarity,
                "same_source": provider_obj.same_source,
                "detect_new_info": provider_obj.detect_new_info,
                "classify_category": provider_obj.classify_category,
                "classify_priority": provider_obj.classify_priority,
                "render_clarification_template": provider_obj.render_clarification,
                "mock_psa": store_obj.psa,
                "send_customer_ack": store_obj.note_ack,
                "notify_customer_created": store_obj.note_created,
                "notify_staff_created": lambda draft: None,
                "notify_staff_pending": lambda draft: None,
            },
        )
            saved_trace = list(steps)
        finally:
            end_trace(token)
        draft = result.get("draft")
        if draft is not None:
            if not draft.trace:
                draft.trace = saved_trace
            note = getattr(provider_obj, "fallback_reason", None) or getattr(provider_obj, "last_error", None)
            if note:
                draft.ai_note = note
            if result.get("status") == "submitted":
                draft.intake_path = "Automatic"
            store_obj.save_draft(draft)
        else:
            result = dict(result)
            result["trace_id"] = store_obj.save_trace(saved_trace)
        return result

    @app.get("/", response_class=HTMLResponse)
    def customer_page(request: Request, sample: str = ""):
        chosen = SAMPLES.get(sample, {})
        return templates.TemplateResponse(
            request,
            "submit.html",
            ctx(
                request,
                portal_user=PORTAL_USER,
                sample=chosen,
                active="submit",
            ),
        )

    @app.post("/submit")
    def submit_portal(
        subject: str = Form(""),
        body: str = Form(""),
    ):
        result = run(
            {
                "channel": "portal",
                "subject": subject,
                "body": body,
                "user": PORTAL_USER,
            }
        )
        return _after_intake(result)

    @app.post("/email")
    def submit_email(
        sender: str = Form(""),
        subject: str = Form(""),
        body: str = Form(""),
    ):
        result = run(
            {
                "channel": "email",
                "from": sender,
                "subject": subject,
                "body": body,
            }
        )
        return _after_intake(result)

    def _after_intake(result: dict):
        status = result.get("status")
        if status == "submitted":
            ticket = result["ticket"]
            draft = result["draft"]
            return RedirectResponse(
                f"/tickets/{ticket.id}?ack=1&created=1&draft={draft.draft_id}",
                status_code=303,
            )
        if status == "pending_review":
            draft = result["draft"]
            reason = result.get("reason") or ""
            suffix = f"?reason={reason}" if reason else ""
            return RedirectResponse(f"/drafts/{draft.draft_id}/outcome{suffix}", status_code=303)
        reason = result.get("reason") or "not_ticket_related"
        trace_id = result.get("trace_id") or ""
        return RedirectResponse(f"/outcome/invalid?reason={reason}&trace={trace_id}", status_code=303)

    @app.get("/outcome/invalid", response_class=HTMLResponse)
    def invalid_outcome(request: Request, reason: str = "not_ticket_related", trace: str = ""):
        messages = {
            "not_ticket_related": "This message is not an IT support request, so no ticket was opened.",
            "not_msp_customer": "The sender is not a customer of Acme IT, so no ticket was opened.",
        }
        return templates.TemplateResponse(
            request,
            "outcome.html",
            ctx(
                request,
                ack=True,
                ticket_created=False,
                heading="No ticket was opened",
                detail=messages.get(reason, "No ticket was opened."),
                draft=None,
                trace_steps=app.state.store.traces.get(trace) or [],
                active="submit",
            ),
        )

    @app.get("/drafts/{draft_id}/outcome", response_class=HTMLResponse)
    def pending_outcome(request: Request, draft_id: str, reason: str = ""):
        draft = app.state.store.drafts.get(draft_id)
        if draft is None:
            return HTMLResponse("That request was not found.", status_code=404)
        if reason == "psa_failed":
            detail = "The ticket system write failed. The request is waiting for review and the original text was kept."
        else:
            detail = "A specialist will review this request. No ticket has been created yet."
        return templates.TemplateResponse(
            request,
            "outcome.html",
            ctx(
                request,
                ack=True,
                ticket_created=False,
                heading="Waiting for review",
                detail=detail,
                draft=draft,
                active="queue",
            ),
        )

    @app.get("/queue", response_class=HTMLResponse)
    def queue_page(request: Request):
        drafts = list(app.state.store.drafts.values())
        pending = [d for d in drafts if d.status == "pending_review"]
        closed = [d for d in drafts if d.status != "pending_review"]

        def _when(item):
            value = getattr(item, "received_at", None)
            return value.isoformat() if hasattr(value, "isoformat") else ""

        pending.sort(key=_when, reverse=True)
        return templates.TemplateResponse(
            request,
            "queue.html",
            ctx(
                request,
                pending=pending,
                closed=closed,
                badges_for=badges_for,
                status_label=status_label,
                active="queue",
            ),
        )

    @app.get("/drafts/{draft_id}", response_class=HTMLResponse)
    def draft_detail(request: Request, draft_id: str, notice: str = "", error: str = ""):
        draft = app.state.store.drafts.get(draft_id)
        if draft is None:
            return HTMLResponse("That request was not found.", status_code=404)
        return _render_detail(request, draft, notice=notice, error=error, confirm_create=False, posted=None)

    def _render_detail(request, draft, *, notice, error, confirm_create, posted):
        readonly = draft.status in ("submitted", "attached", "rejected")
        blocking_missing = [name for name in draft.missing_fields if name in P0_REQUIRED]
        optional_missing = [name for name in draft.missing_fields if name not in P0_REQUIRED]
        values = {}
        for name in EDITABLE_FIELDS:
            current = draft.fields[name].value or ""
            if posted and name in posted and posted[name] is not None:
                current = posted[name]
            values[name] = current
        return templates.TemplateResponse(
            request,
            "detail.html",
            ctx(
                request,
                draft=draft,
                readonly=readonly,
                values=values,
                badges=badges_for(draft),
                status_label=status_label(draft),
                reasons=[explain_reason(item) for item in (draft.route_reason or [])],
                dup_type=DUP_TYPES.get(getattr(draft.duplicate, "dup_type", ""), ""),
                dup_action=duplicate_action_text(draft.duplicate),
                earlier_request=earlier_pending_request(app.state.store, draft.duplicate),
                original_subject=highlight(
                    getattr(draft, "source_subject", "") or "",
                    evidence_quotes(draft),
                ),
                original_body=highlight(
                    getattr(draft, "source_body", "") or "",
                    evidence_quotes(draft),
                ),
                notice=notice,
                error=error,
                confirm_create=confirm_create,
                blocking_missing=blocking_missing,
                optional_missing=optional_missing,
                active="queue",
            ),
        )

    @app.post("/drafts/{draft_id}/action")
    def draft_action(
        request: Request,
        draft_id: str,
        action: str = Form(...),
        confirmed: str = Form(""),
        field_summary: str | None = Form(None),
        field_description: str | None = Form(None),
        field_company: str | None = Form(None),
        field_priority: str | None = Form(None),
        field_category: str | None = Form(None),
        field_contact: str | None = Form(None),
        field_device: str | None = Form(None),
        field_impact: str | None = Form(None),
    ):
        draft = app.state.store.drafts.get(draft_id)
        if draft is None:
            return HTMLResponse("That request was not found.", status_code=404)
        posted = {
            "summary": field_summary,
            "description": field_description,
            "company": field_company,
            "priority": field_priority,
            "category": field_category,
            "contact": field_contact,
            "device": field_device,
            "impact": field_impact,
        }
        if action == "create_new" and confirmed != "yes":
            return _render_detail(
                request,
                draft,
                notice="",
                error="",
                confirm_create=True,
                posted=posted,
            )

        edits = {name: value for name, value in posted.items() if value is not None}
        store_obj: Store = app.state.store
        if action in ("submit", "create_new"):
            store_obj.psa.next_path = "Human review"
            draft.intake_path = "Human review"

        def _attach(ticket_id, current):
            store_obj.psa.add_note(ticket_id, current)
            return {"ok": True, "ticket_id": ticket_id}

        try:
            apply_agent_action(
                draft,
                action,
                edits,
                submit_to_mock_psa_fn=lambda current: submit_to_mock_psa(
                    current,
                    mock_psa=store_obj.psa,
                    notify_customer_created=store_obj.note_created,
                    notify_staff_created=lambda item: None,
                    notify_staff_pending=lambda item: None,
                ),
                attach_to_existing=_attach,
            )
        except AgentActionError as exc:
            store_obj.psa.next_path = "Automatic"
            text = str(exc)
            if text == "unresolved duplicate":
                if getattr(draft.duplicate, "target_kind", "ticket") == "pending_draft":
                    message = (
                        "This request still matches an earlier request that is waiting for review. "
                        "Ignore it, or use Create new anyway."
                    )
                else:
                    message = (
                        "This draft still matches an open ticket. "
                        "Attach it, ignore it, or use Create new anyway."
                    )
            elif text == "pending draft is not a ticket":
                message = (
                    "This matches a request that is still waiting for review, "
                    "so it cannot be attached to a ticket. "
                    "Open the earlier request, ignore this one, or use Create new anyway."
                )
            elif text.startswith("missing "):
                field_name = text.split(" ", 1)[1]
                message = f"{FIELD_LABELS.get(field_name, field_name)} is required before you can submit."
            elif "duplicate" in text:
                message = "There is no duplicate ticket to attach to."
            else:
                message = "That action could not be completed."
            return _render_detail(
                request,
                draft,
                notice="",
                error=message,
                confirm_create=False,
                posted=posted,
            )

        store_obj.save_draft(draft)
        if action in ("submit", "create_new") and draft.status == "submitted" and draft.psa_ticket_id:
            return RedirectResponse(
                f"/tickets/{draft.psa_ticket_id}?ack=1&created=1&draft={draft.draft_id}",
                status_code=303,
            )
        if action == "attach" and draft.psa_ticket_id:
            return RedirectResponse(
                f"/tickets/{draft.psa_ticket_id}?attached=1&draft={draft.draft_id}",
                status_code=303,
            )
        if action == "ignore":
            return RedirectResponse(f"/drafts/{draft.draft_id}?notice=ignored", status_code=303)
        if action == "reject":
            return RedirectResponse(f"/drafts/{draft.draft_id}?notice=rejected", status_code=303)
        return RedirectResponse(f"/drafts/{draft.draft_id}", status_code=303)

    @app.get("/inbox", response_class=HTMLResponse)
    def inbox_page(request: Request, sample: str = ""):
        chosen = SAMPLES.get(sample, {})
        if chosen.get("panel") != "email":
            chosen = {}
        return templates.TemplateResponse(
            request,
            "inbox.html",
            ctx(request, sample=chosen, active="inbox"),
        )

    @app.post("/inbox/upload")
    async def inbox_upload(file: UploadFile = File(...)):
        raw = await file.read()
        if len(raw) > 1_000_000:
            return HTMLResponse("That file is too large.", status_code=400)
        text = raw.decode("utf-8", errors="replace")
        sender, subject, body = _parse_uploaded_message(text, file.filename or "")
        result = run(
            {
                "channel": "email",
                "from": sender or "unknown@example.com",
                "subject": subject or "(no subject)",
                "body": body,
            }
        )
        return _after_intake(result)

    @app.get("/tickets", response_class=HTMLResponse)
    def psa_list(request: Request):
        tickets = list(app.state.store.psa.tickets.values())
        return templates.TemplateResponse(
            request,
            "psa_list.html",
            ctx(request, tickets=tickets, active="psa"),
        )

    @app.get("/psa", include_in_schema=False)
    def legacy_ticket_list():
        return RedirectResponse("/tickets", status_code=307)

    @app.get("/psa/{ticket_id}", include_in_schema=False)
    def legacy_ticket(ticket_id: str, request: Request):
        target = f"/tickets/{ticket_id}"
        if request.url.query:
            target = f"{target}?{request.url.query}"
        return RedirectResponse(target, status_code=307)

    @app.get("/tickets/{ticket_id}", response_class=HTMLResponse)
    def psa_ticket(
        request: Request,
        ticket_id: str,
        ack: int = 0,
        created: int = 0,
        attached: int = 0,
        draft: str = "",
    ):
        record = app.state.store.psa.tickets.get(ticket_id)
        if record is None:
            return HTMLResponse("That ticket was not found.", status_code=404)
        notes = app.state.store.psa.notes.get(ticket_id, [])
        return templates.TemplateResponse(
            request,
            "psa.html",
            ctx(
                request,
                ticket=record,
                notes=notes,
                show_ack=bool(ack),
                show_created=bool(created),
                show_attached=bool(attached),
                draft_id=draft,
                active="psa",
            ),
        )

    @app.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    @app.get("/health")
    def health():
        return {"ok": True, "provider": app.state.provider.name}

    return app


def _parse_uploaded_message(text: str, filename: str) -> tuple[str, str, str]:
    """Read a pasted .eml or a plain text note. Missing headers stay empty."""
    if filename.lower().endswith(".eml") or text.lstrip().lower().startswith("from:"):
        headers: dict[str, str] = {}
        lines = text.splitlines()
        index = 0
        while index < len(lines) and lines[index].strip():
            if ":" in lines[index]:
                key, value = lines[index].split(":", 1)
                headers[key.strip().lower()] = value.strip()
            index += 1
        body = "\n".join(lines[index + 1 :]).strip()
        return headers.get("from", ""), headers.get("subject", ""), body or text.strip()
    return "", filename or "", text.strip()


app = create_app()


def main() -> None:
    import uvicorn

    port = int(os.getenv("PORT", "8000"))
    uvicorn.run("intake.web:app", host="0.0.0.0", port=port, reload=False)


if __name__ == "__main__":
    main()
