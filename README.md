# AI Ticket Intake

Demo for an MSP service desk. A portal request or a sample email runs through a post-hoc pipeline: relevance, structuring, customer match, duplicate check, completeness, classification, a confidence gate, secondary review, then either a mock PSA write or the pending-review queue.

The three scripted scenarios:

| Scenario | What it shows |
|---|---|
| A | Portal request, high confidence, automatic ticket |
| B | Short unclear email, missing device, low-confidence category, clarification draft, then a reviewer corrects the category |
| C | Follow-up that matches open ticket TKT-1042 and should be attached, not created again |

## Configure the language model

Copy the example env file and leave the provider on `stub` until you have a key:

```bash
cp .env.example .env
```

| Variable | Default | Purpose |
|---|---|---|
| `LLM_PROVIDER` | `stub` | `stub` is the deterministic fixture. `openai` calls a live model. |
| `LLM_MODEL` | `gpt-4o-mini` | Model name when `LLM_PROVIDER=openai`. |
| `LLM_API_KEY` | empty | Bearer token. Never commit a real key. |
| `LLM_BASE_URL` | `https://api.openai.com/v1` | Any OpenAI-compatible `/chat/completions` endpoint. |

`stub` needs no key. It is what the test suite uses, and it is the fallback when `LLM_PROVIDER=openai` but `LLM_API_KEY` is empty.

If a live call fails, times out, or returns a fact that is not quoted from the source text, that field is left empty and the draft waits for review. The pipeline does not invent asset tags, names, or counts.

## Run the app

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
python -m intake.web
```

Open http://127.0.0.1:8000 . The footer shows which provider is active. Drafts and mock tickets are stored in `data/intake-store.json`. Delete that file to reset ticket numbers so the next create is `PSA-2001` again.

## Run the tests

```bash
pytest
```

Tests force `LLM_PROVIDER=stub` and disable network access. They do not call a live model.

## Click-through

Signed-in portal user: **Jane Chen**, Contoso Retail. Existing ticket: **TKT-1042**, VPN drops, In Progress.

### Scenario A — automatic ticket

1. Open **New request**.
2. Click **Load scenario A**. Confirm the subject is “Outlook cannot send or receive emails”.
3. Click **Submit**.
4. The result shows **We received your feedback**, then **Ticket created**, ticket **PSA-2001**, board **Service Desk**, status **New**, path **Automatic**.
5. Click **View analysis** for the summary, confidence, and evidence. Impact and device stay empty.

### Scenario B — missing detail and a wrong category

1. Open **New request** and click **Load scenario B**.
2. Click **Import email**.
3. You see **We received your feedback** and **Waiting for review**. You do not see **Ticket created**.
4. Open **Pending review**. The row has **Missing fields** and **Low confidence**.
5. Open the draft. The left side is the original note. The right side suggests category **Software / Application** at **0.48**. **Clarification draft** asks which printer, what happens, and who is affected. Device is empty.
6. Change category to **Hardware / Printer**, set device to `3F-HP-402`, and click **Confirm submit**.
7. The result says **Ticket created**. Path is **Human review**. The device evidence includes `agent_edit`.

### Scenario C — duplicate

1. Click **Load scenario C**, then **Import email**.
2. The queue shows **Possible duplicate**.
3. Open the draft. The card lists **TKT-1042**, similarity **0.91**, type **Same-source follow-up**, with **Confirm attach**, **Create new anyway**, and **Ignore**.
4. Click **Confirm attach**. The mock PSA adds a timeline note on TKT-1042 and says no new ticket was created.
5. Optional: import scenario C again, click **Create new anyway**, then **Confirm create new** on the second prompt. That clears the duplicate warning and opens a new ticket.
6. Optional: **Ignore** sets the draft to rejected and shows **Ignored**. No ticket is created.

A non-ticket sample (**Load a non-ticket note**) still shows **We received your feedback**, then explains that no ticket was opened.

## What this demo does not do

No multi-tenant isolation, knowledge base, audit log, real PSA, real mailbox, or live phone questioning. The mock PSA is in-memory plus the local JSON file.
