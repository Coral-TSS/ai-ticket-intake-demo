# AI Ticket Intake

Service desk intake for Acme IT. A customer portal request or a mailbox message runs through relevance, structuring, customer match, duplicate check, completeness, classification, a confidence gate, and secondary review, then either a ticket write or the pending-review queue. Each request keeps a processing trace of the tools, documents, and decisions.

Paths you can walk:

| Scenario | What it shows |
|---|---|
| A | Portal request, high confidence, automatic ticket |
| B | Short unclear email, missing device, low-confidence category, clarification draft, then a reviewer corrects the category |
| C | Follow-up that matches open ticket TKT-1042 and should be attached, not created again |

## Configure the language model

Copy the example env file:

```bash
cp .env.example .env
```

```powershell
Copy-Item .env.example .env
```

Leave the live-model lines commented to use the rules engine. The header shows **Rules engine (stub)**. To use a live OpenAI-compatible model, uncomment these four lines in `.env` and fill the key. Do not commit the key.

```
LLM_PROVIDER=openai
LLM_MODEL=deepseek-flash
LLM_API_KEY=your-key
LLM_BASE_URL=https://api.deepseek.com
```

Restart the app after saving `.env`. The header then shows **Live model · deepseek-flash**. If a call falls back, the header shows **AI fallback** and the reason. `LLM_BASE_URL` can be `https://api.deepseek.com` or `https://api.deepseek.com/v1`. Any other OpenAI-compatible `/chat/completions` endpoint works the same way.

| Variable | Purpose |
|---|---|
| `LLM_PROVIDER` | `openai` for a live model. Unset or `stub` uses the rules engine. |
| `LLM_MODEL` | Model name sent to the API. Example: `deepseek-flash`. |
| `LLM_API_KEY` | Bearer token. Required for the live model. |
| `LLM_BASE_URL` | API origin. Example: `https://api.deepseek.com`. |

The live model can call `lookup_customer`, `search_existing_tickets`, `get_gate_rules`, and `search_knowledge_base`. A failed or unreadable relevance call scores 0, below 0.55, so the message is not filed as a ticket. Other failed field calls stay empty. Facts that are not quoted from the message or a tool result are dropped. The tests force the stub and never call the network.

## Run the app

### macOS or Linux

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
python -m intake.web
```

### Windows (PowerShell)

```powershell
py -3 -m venv .venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
Copy-Item .env.example .env
python -m intake.web
```

`Set-ExecutionPolicy -Scope Process` lasts only for that PowerShell window. It lets `Activate.ps1` run when the user policy blocks scripts. If `py` is not installed, use `python` instead.

Open http://127.0.0.1:8000 . The footer shows which provider is active. The app reads and writes UTF-8. Drafts and mock tickets are stored in `data/intake-store.json`.

Reset the store so the next created ticket is `PSA-2001` again:

```bash
rm -f data/intake-store.json
```

```powershell
Remove-Item -Force data\intake-store.json -ErrorAction SilentlyContinue
```

Stop the server first, then delete the file, then start the server again.

## Run the tests

```bash
pytest
```

```powershell
python -m pytest
```

Tests force `LLM_PROVIDER=stub` and disable network access. They do not call a live model.

## Pages

- **Customer portal** (`/`) — signed-in customer submits a request.
- **Email intake** (`/inbox`) — paste a mailbox message or upload a `.txt` / `.eml` file.
- **Pending review** (`/queue`) — frontline queue.
- **Tickets** (`/tickets`) — service desk tickets, including open ticket TKT-1042.

Every draft has a **Processing trace**: each pipeline step, the tool that ran, the customer record or tickets or knowledge passages that were read, and later human actions. Open **View analysis** on a ticket, or the draft itself, and use the Processing trace section. On a live model the same panel includes the model name and latency, and any tool the model called.

Sample messages for a local check (not shown as buttons):

- Portal prefill: http://127.0.0.1:8000/?sample=a
- Email prefill: http://127.0.0.1:8000/inbox?sample=b and `?sample=c`
- Non-ticket note: http://127.0.0.1:8000/inbox?sample=unrelated

### Path A — automatic ticket

1. Open **Customer portal**, use the prefill link or paste the Outlook message, and click **Submit**.
2. You see **We received your feedback**, then **Ticket created**, **PSA-2001**, board **Service Desk**, status **New**, path **Automatic**.
3. Click **View analysis**. The trace lists receive, relevance, structuring, `lookup_customer`, `search_existing_tickets`, `search_knowledge_base`, the gate rules, secondary review, and the PSA write. Company confidence is **0.98** and contact is **0.95**.

### Path B — missing detail and a wrong category

1. Open **Email intake** with `?sample=b` and click **Import message**.
2. You see the acknowledgement and **Waiting for review**, not **Ticket created**.
3. **Pending review** shows **Missing fields** and **Low confidence category**.
4. The draft shows category **Software / Application** at **0.48**, the clarification draft, and the printer guide under **Documents read**.
5. Set category to **Hardware / Printer**, device to `3F-HP-402`, and click **Confirm submit**. Path is **Human review**. The trace gains a human action.

### Path C — duplicate

1. Import `?sample=c`.
2. The queue shows **Possible duplicate**. The card lists **TKT-1042**, similarity **0.91**, **Confirm attach**, **Create new anyway**, and **Ignore**. There is no **Confirm submit**.
3. **Confirm attach** adds a timeline note and does not create a ticket.
4. Import again, click **Create new anyway**, then **Confirm create new**.
5. Import again and click **Ignore**. The draft shows **Ignored**.

A non-ticket note (`?sample=unrelated`) shows the acknowledgement, then **No ticket was opened**, with a short trace that stops at the relevance check.

## What is still local

Tickets are stored in `data/intake-store.json`, not in a real PSA. Email intake accepts a pasted or uploaded message; it does not pull a live mailbox. There is no multi-tenant isolation and no phone channel. The sample knowledge base is the four files in `intake/knowledge/`.
