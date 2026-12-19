# AskIT Desk

AskIT Desk is a Python capstone project for the IIT Patna GenAI Development Program.
The assistant helps employees at a fictional organization find IT
troubleshooting articles, check their support tickets and raise new tickets.

## Fresh install

Run these commands on macOS or Linux from the project directory containing
`app.py` and `requirements.txt`. You need `uv`, the `sqlite3` command-line tool,
and internet access for the initial downloads.

### 1. Create the Python environment

```sh
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
```

### 2. Configure the model

```sh
cp -n .env.example .env
```

Open `.env` in your editor. The template selects OpenAI and `gpt-4.1-mini`.
Set `OPENAI_API_KEY` in the copy to a key from an API account with access to
that model. Keep credentials in the Git-ignored `.env`. The copy command
preserves an existing configuration.

For local inference, start Ollama on port 11434, set `ASKIT_LLM_PROVIDER=ollama`
and set `ASKIT_LLM_MODEL` to an installed model tag that supports tool calling
and structured JSON output. You can leave `OPENAI_API_KEY` empty in this mode.

### 3. Create the SQLite tables and import the employees

Each fresh clone starts without `runtime/`. Run this block once against a new
database. The four migrations create the application tables. The CSV supplies
20 active fictional employee profiles (`EMP001` through `EMP020`) for the
Employee ID screen. Tickets start empty.

```sh
mkdir -p runtime
sqlite3 -bail runtime/askit.db <<'SQL'
.read migrations/001_create_employees.sql
.read migrations/002_create_tickets.sql
.read migrations/003_create_operations.sql
.read migrations/004_create_employee_preferences.sql
.import --csv --skip 1 data/seed/employees.csv employees
SELECT count(*) AS active_employees FROM employees WHERE active = 1;
SELECT count(*) AS initial_tickets FROM tickets;
SQL
```

The two counts should be `20` and `0`, respectively.

### 4. Build both knowledge indexes and verify search

From the project root, run the following as the operating-system user who
will launch Streamlit. The first command builds the SQLite FTS5 and Chroma
indexes from the supplied knowledge articles under `data/seed/knowledge/`.
On a new machine, Chroma downloads `all-MiniLM-L6-v2` during the build if
it is missing, so allow internet access for this step.

```sh
.venv/bin/python -m askit_desk.knowledge index
.venv/bin/python -m askit_desk.knowledge search "VPN drops"
```

Set `KB_SEARCH_BACKEND` in the project’s `.env` to choose which index is searched.
Use `chroma` (default) for semantic search or `sqlite` for keyword search.
Expect the search to report the selected backend and a hit for `KB-VPN-001`.

### 5. Launch and verify

```sh
.venv/bin/python -m streamlit run app.py
```

Open the local URL printed by Streamlit, enter `EMP001`, and select **Continue**.
To try ticket lookup, first ask “Please raise a ticket: the HDMI port on my
office laptop is broken.” Review the draft, confirm it, then ask for the
status using the ticket ID from the receipt. On subsequent starts, run only
the launch command.

## Try the chat

Ask “How do I reset my VPN password?” to see a how-to answer from the fictional
company guide `KB-VPN-002`. Workplace IT information requests can go straight to
knowledge search. Answers use sentences from a retrieved article and show its citation.
When the articles do not cover the request, AskIT can report that it found no guidance.
Unrelated topics are routed to a brief scope reminder.

Try typing “VPN connection is getting dropped in my Office Laptop.” For a standalone VPN or Wi-Fi drop report, the supervisor can correct an unnecessary request for the service or symptom and send the original wording to knowledge search.
Factual answers such as “Does the company VPN use my work account password?” appear as
plain text with the source citation. After actionable troubleshooting steps, choose **Yes, resolved**, choose **Still need help — raise a ticket**,
or type a correction in the chat box. The ticket option carries the issue into a draft
for your review. The intake model proposes a short title, and the reported issue becomes
the description. If the title is missing, AskIT uses the first line of the description
(up to 160 characters). You can also choose
the ticket option when search asks for clarification or finds no matching guidance.
For example, "VPN connectivity issue from my office laptop" is enough to describe a
ticket, even when the reason for the connection problem is unknown. An empty intake can use the reported symptom immediately. If this chat
already has draft details, the button shows the outstanding question or the current
preview. Cancelling a preview lets you start another draft in the same chat.
Submission requires confirmation of the displayed preview.

Choose **Logout** below your employee name in the sidebar to clear the browser
session’s chat history and return to the Employee ID screen. Tickets and saved
preferences remain in SQLite.
For ticket status, use a ticket owned by that profile. A draft
preview shows the fields that a subsequent confirmation approves. The sidebar
lets you start a new chat or revisit an earlier one for the selected profile.
The transcript and chat selector live in the current browser session; a full
page reload starts a new session. Ticket records and workflow checkpoints are
stored in SQLite.

## Architecture

The Streamlit screen sends each typed message, the selected employee, and the
current chat ID to the LangGraph supervisor. The supervisor can answer a
greeting, ask for clarification, or route the turn to a specialist.

```mermaid
flowchart TD
    UI[Streamlit chat] -->|Message and eligible context from the last turn| S[LangGraph supervisor]
    S -->|IT question or symptom| K[Knowledge agent]
    K -->|knowledge_search with optional article_id filter| KB[ChromaDB or SQLite FTS5]
    S -->|Save, show or forget a preference| P[Employee preferences]
    P --> DB
    S -->|Ticket status| L[Ticket lookup]
    L -->|Employee-scoped lookup| DB[(askit.db)]
    S -->|Create or review| T[Ticket draft and review workflow]
    UI -->|Raise ticket after troubleshooting| T
    T -->|Save or resume draft| CP[(checkpoints.sqlite)]
    T -->|Confirmed submission| D[Duplicate check and ticket service]
    D -->|New ticket or existing ticket plus operation receipt| DB
    D -->|Possible duplicate or unresolved search| T
    T -->|Show candidate and ask for distinction or fresh consent| UI
```

| Follow a turn in the code | What happens |
|---|---|
| [Chat screen](app.py) → [supervisor](askit_desk/agents/supervisor.py) | Typed messages enter through `handle_message()`. The **Still need help — raise a ticket** button calls `start_ticket_from_issue()` with the issue already on screen. |
| [Knowledge agent](askit_desk/agents/knowledge.py) → [knowledge search](askit_desk/knowledge.py) | Python runs the search tool. The agent uses retrieved passages to answer with article citations. `KB_SEARCH_BACKEND` selects Chroma vector search or SQLite full-text search. |
| [Ticket lookup](askit_desk/agents/ticket_lookup.py) → [ticket tools](askit_desk/tools/tickets.py) | Python recognizes common status requests and exact IDs. Other phrasings can use model-assisted ID extraction. The lookup is scoped to the selected employee. |
| [Ticket workflow](askit_desk/agents/ticket.py) → [ticket service](askit_desk/ticket_service.py) | The workflow collects missing fields and shows a draft. Employee confirmation authorizes that version. The service checks for active duplicates in the same transaction as creation. |

### Ticket review and duplicate decisions

**When a possible duplicate is found**, the workflow saves the draft and asks
what differs. For example, “This is my Windows laptop. The existing ticket was for
my Mac. Create a new ticket.” In this microphone example the new draft shows
`Device ref: Windows laptop` and `Category: hardware`. The Mac belongs to the
comparison with the earlier ticket. AskIT shows the draft, the specific ticket ID and
the employee’s explanation, then asks “Create a separate ticket for this draft?”
Confirm that preview with “Yes” or “Create a separate ticket.” A creation request
alone at the earlier clarification step leaves the question open.

Within the SQLite write transaction, AskIT compares active tickets again. Only
possible matches individually reviewed for this draft can be set aside. A new
possible match prompts another review. A complete search with exactly one strong
match returns that existing ticket. Multiple strong matches or an incomplete search
keep the draft in clarification. A reviewed ticket that becomes a strong match is
evaluated under the same rules.

| Stage | Code and state |
|---|---|
| Display the candidate | `_submit()` in [ticket.py](askit_desk/agents/ticket.py) checkpoints the candidates. The clarification identifies the ticket the employee should compare first. |
| Prepare a separate-ticket preview | [Ticket reply interpretation](askit_desk/agents/ticket_reply.py) extracts a `difference_quote`. Python checks it against the employee’s words. The workflow saves the explanation under that candidate ID in `reviewed_differences` and issues a fresh confirmation ID. |
| Confirm and recheck | [TicketAuthorization](askit_desk/ticket_authorization.py) binds the reviewed candidate IDs to the approved draft, employee, thread, operation and expiry. Under the SQLite write lock, `_check_duplicate()` sets aside those IDs only while they are possible matches. A successful operation records its receipt in the same transaction. |

### Where state lives

| State | Storage and lifetime |
|---|---|
| Chat transcript and knowledge follow-up | Streamlit session state holds the turns for each chat. On a new message, the app checks only the immediately preceding turn in that chat. A knowledge turn can supply its issue and pending question. A successful cited answer also supplies the employee’s question, the displayed answer and its `article_id`. Starting a new chat gives it an empty history. |
| Ticket draft and pending review | LangGraph saves the workflow in `runtime/checkpoints.sqlite`. The backend can resume it with the same employee and thread IDs after a process restart. |
| Cross-chat preferences and business records | `runtime/askit.db` stores the employee’s explicitly saved troubleshooting style, employee profiles, tickets and operation receipts. |

## Cross-chat troubleshooting preferences

For an existing database with migrations 001–003, run this once before starting the updated app:

```sh
sqlite3 -bail runtime/askit.db ".read migrations/004_create_employee_preferences.sql"
```

Enter your employee ID and say “Remember that I prefer brief troubleshooting guidance.”
Start a new chat under the same employee and ask “What preference have you saved for me?”
Preferences live in `employee_preferences` in `runtime/askit.db`, keyed by employee ID.
The supervisor interprets save, show, and forget in its routing call. The Python handler
uses the profile selected in Streamlit for every database operation.

A brief answer shows the first cited step with the rest available to expand.
Numbered steps show all the selected guidance and are the default for new profiles.
“My VPN keeps disconnecting. Give me numbered steps this time” overrides the format for one
answer. “Forget my troubleshooting preference” removes the saved default across chats.
Ticket checkpoints and the visible chat transcript have their own lifetimes.

## Current stage

Ticket lookup and creation use SQLite. Pydantic validates ticket drafts before a write.
The read-only `check_duplicate()` service compares validated drafts with the selected
employee's open and in-progress tickets. Its outcomes are `existing`,
`needs_clarification`, and `no_match`. `create_ticket()` repeats the check on its write connection after
`BEGIN IMMEDIATE`. A strong match returns the existing ID, an ambiguous result raises
`TicketClarificationRequired`, and a new issue is inserted and committed. A competing
writer waits up to five seconds for SQLite's write lock.

From the project root, install the dependencies into the existing virtual environment
and run the test suite:

```sh
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/python -m unittest discover -s tests -v
```

## Operation receipts

On a database already using migrations 001 and 002, apply migration 003 once
from the project root:

```sh
sqlite3 -bail runtime/askit.db ".read migrations/003_create_operations.sql"
```

The application generates an operation ID (for example, `str(uuid4())`) once per
submission and retains it across retries. Pass it as the `operation_id` keyword
to `create_ticket()`. Omitting it starts a fresh operation. A successful
submission saves the employee, a SHA-256 hash of the validated draft, the ticket
ID, the outcome (`created` or `existing`), and the UTC timestamp in `operations`.
Retrying the same operation returns its ticket ID even after closure. Reusing
the ID with a changed draft or another employee raises `OperationConflict`.

## Ticket submission metrics

`create_ticket()` measures elapsed seconds with a monotonic clock, including
draft validation, SQLite lock waits and commit or rollback. Read the local
Prometheus snapshot **in the same Python process** after making ticket calls:

```python
from askit_desk.observability.metrics import export_metrics

print(export_metrics())
```

The `askit_ticket_submission_duration_seconds` histogram exposes `_count`
(attempts), `_sum` (total seconds) and cumulative `_bucket` values for each
outcome: created, existing, replayed, needs_clarification, denied, invalid_input
or failed. An invalid draft or operation ID counts as invalid_input. An inactive
profile or conflicting replay counts as denied. Database errors count as failed.
A receipt replay contributes one timed attempt. Each process has its own
counters and starts fresh on restart.

## Chat and ticket tracing

Set `ASKIT_TRACE_MODE=console` before starting Python. The default is `off`.
For a demo from the project root using only a temporary test database:

```sh
ASKIT_TRACE_MODE=console .venv/bin/python -m unittest discover -s tests -p test_ticket_draft.py -k persists_validated_fields
```

Each JSON line on stderr is one completed OpenTelemetry span. Group by `trace_id`
and follow `parent_span_id` to the `create_ticket` span. Durations are milliseconds;
the parent outcome matches the Prometheus label. Replay skips duplicate checking
and inserts. The background exporter flushes periodically and at normal process
exit. The console mode works offline.

To send traces to LangSmith, set `LANGSMITH_API_KEY` in the local `.env`
and start the app with:

```sh
ASKIT_TRACE_MODE=langsmith .venv/bin/python -m streamlit run app.py
```

You can also set `ASKIT_TRACE_MODE=langsmith` in `.env` and restart the app.
In LangSmith, select the registered agent **askit-desk**, open **Tracing**, and
select the **local** environment. Look for a root run named `chat.turn`.
Register the agent in your workspace before the first run. To use another agent
or environment, set `LANGSMITH_AGENT_ID` or `LANGSMITH_AGENT_ENVIRONMENT`.
If you explicitly set `LANGSMITH_PROJECT`, AskIT sends traces to that legacy
project instead. Leave this setting unset to use the agent's Tracing page.
In production, `langsmith` sends spans only to LangSmith. AskIT application
warnings and errors go to stderr through Python logging, where the deployment
platform can collect them. For example, a database failure during ticket lookup
logs the error type. A missing LangSmith key disables tracing and produces a
local warning. Use `console` mode for local span inspection.

The default endpoint is the US LangSmith API. For a regional workspace set
`LANGSMITH_ENDPOINT` to its HTTPS API base URL. Leave LangChain automatic
payload tracing off.

Each turn records the route and result status. Child spans measure routing,
model requests, search, lookup, and ticket writes when those operations run.
AskIT sends fixed step names, timings, trace identifiers, and selected outcome
fields. Chat text, ticket contents, and employee identifiers stay out of these
spans. Export runs on a background worker. During an outage, its bounded queue
can drop spans while ticket processing continues.

## Search the local knowledge indexes

To try either backend from the project root, run its search command:

```sh
KB_SEARCH_BACKEND=sqlite .venv/bin/python -m askit_desk.knowledge search "VPN drops"
KB_SEARCH_BACKEND=chroma .venv/bin/python -m askit_desk.knowledge search "my remote connection keeps cutting out"
```

The seed folder includes six JSON articles, two text-based PDFs, and two UTF-8 text
guides. For a demo, search for "laptop microphone silent in meetings" (PDF) or
"mailbox storage quota full" (text). PDF results include the physical page number
(starting at 1); JSON and text files use a filename citation.

### Rebuild the knowledge indexes

Run this command from the project root to restore missing local indexes or
after you add, edit, or delete a guide. It builds both indexes from the seed
articles regardless of the `KB_SEARCH_BACKEND` setting.

```sh
.venv/bin/python -m askit_desk.knowledge index
```

To add a short PDF or text guide, save it in `data/seed/knowledge/` with a unique
article ID as the filename stem. Add its filename, title, service and version to
`documents.toml` in that folder, following the existing entries. Increment the version
when you revise the guide. PDFs need selectable text; scanned images require OCR
before ingestion.

Short articles stay in one chunk. Longer passages are split recursively at paragraph,
sentence, then word boundaries, up to 800 characters per chunk. PDF pages are
processed separately, so each passage belongs to exactly one physical page.
Chunk IDs such as `KB-VPN-001#chunk-1` identify the passage selected for the
answer. Rebuild indexes created by earlier versions to enable page citations. SQLite FTS5 indexes the title and body and ranks
keyword matches with BM25. Chroma stores the combined text, its local MiniLM
embedding and citation metadata.

Each build writes a fresh directory under `runtime/knowledge/` containing
`articles.sqlite` and `chroma/`. It verifies chunk IDs and versions in both
stores before atomically replacing the `active` pointer.

Set `KB_SEARCH_BACKEND` in the
environment or project `.env` to select a reader; `KNOWLEDGE_BACKEND` is also
accepted. Chroma is the default. Both return ranked excerpts with citations.

## Knowledge search tool

To search the local indexes through the LangChain tool, run this from the project root:

```sh
KB_SEARCH_BACKEND=chroma .venv/bin/python -c 'from askit_desk.tools.knowledge import knowledge_search; print(knowledge_search.invoke({"query": "VPN drops", "service": "vpn", "top_k": 1}))'
```

Use `KB_SEARCH_BACKEND=sqlite` for keyword search. The tool accepts a query of
1–500 characters, an optional service and 1–5 results (default 3). Invalid
arguments raise a Pydantic validation error. A successful search returns `ok`
with ranked excerpts, IDs, versions, source paths and scores. An empty result
returns `not_found`; an inaccessible index returns `unavailable`.

FTS5 matches non-stopword terms and reports negated BM25 rank. Chroma reports
cosine similarity and keeps scores of at least 0.25, a starting cutoff checked
against the five starter articles. Scores are backend-specific. Re-evaluate
relevance when the articles or embedding model change.

## Ticket lookup tool

The application creates the tool with the selected employee's ID. Create a new
tool when switching profiles. Only the exact ticket ID appears in the model's
schema. With the virtual environment active, this example uses a fictional
profile and ticket ID; substitute a pair that exists in your local database:

```sh
python -c 'from askit_desk.tools.tickets import build_ticket_lookup; lookup = build_ticket_lookup(employee_id="EMP001"); print(lookup.invoke({"ticket_id": "T1"}))'
```

An active owner receives the ticket ID, title, description, status and priority. Missing
tickets and tickets outside that profile return the same `not_found` result.
A database error returns `unavailable`.

## Ticket creation tool

After establishing employee intent, trusted application code uses
`TicketAuthorization.for_draft(...)` with the selected employee, current thread,
stable operation ID, validated draft and timezone-aware expiry. For a separate-ticket
preview it also binds the reviewed candidate IDs. Pass that approval
and the active context to `build_create_ticket()`. The submit node invokes the tool
with the approved `TicketDraft` fields. An absent, expired or mismatched approval gives `denied`.
An ambiguous issue gives `needs_clarification` with the employee’s matching tickets. The chat shows each candidate’s ID, status, title and saved description for comparison.
A successful call returns the ticket ID, operation ID and `created`, `existing`
or `replayed` outcome. An application rebuilding the tool for a retry must reuse
the original operation ID. Keep the bound tool local to the active submission.

Run the creation and replay walkthrough against a temporary database:

```sh
.venv/bin/python -m unittest discover -s tests -p test_create_ticket_tool.py -v
```

## Employee ticket confirmation

The existing ticket workflow now uses a LangGraph state graph. Run
`present(draft)` on a `TicketConfirmation` for the selected employee and chat.
The review node returns the preview and pauses at `interrupt()`. SQLite saves
the draft, its confirmation ID and its five-minute expiry in
`runtime/checkpoints.sqlite`, alongside the business database `runtime/askit.db`.

After restarting Python, construct `TicketConfirmation` with the same employee,
thread and database path. Call `pending_preview()` to redisplay the saved
question. Use `pending_interaction()` to restore a possible-duplicate clarification.
Call `respond(confirmation_id=..., decision="confirm")` to resume an approval preview.
The submit node uses the existing ticket tool and its operation receipt.
An edit takes a revised `TicketDraft` and pauses with a new confirmation ID.
Cancel clears the review. A temporary database failure allows retry using the
original confirmation ID within the approval window.

The application supplies the trusted employee and thread IDs. The checkpointer
keys state by that pair. Each write turn takes a short SQLite write transaction
on the checkpoint file. The transaction ends before control returns to the employee.
For employee text, call `respond_to_text()` with the ID of the preview the employee
saw. Use the structured `respond()` method for an explicit UI action such as a
confirmation button.

Run the restart example from the project root after installing the requirements:

```sh
.venv/bin/python -m unittest discover -s tests -p test_ticket_confirmation.py -k restart -v
```

The test starts a separate Python process to show the draft, waits for it to
exit, then reloads the preview and confirms it using temporary SQLite files.

## Interpret an employee's reply

Choose a model that supports JSON schema output. Use these environment variables
in the shell or in the project's local `.env`:

| Setting | Value |
| --- | --- |
| `ASKIT_LLM_PROVIDER` | `ollama` (default, local) or `openai` |
| `ASKIT_LLM_MODEL` | The installed Ollama model tag or the OpenAI API model ID |
| `OPENAI_API_KEY` | Required only when selecting `openai` |

Local mode calls Ollama on port 11434. Cloud mode sends the displayed draft
fields and the employee's reply to OpenAI. The provider receives no application
employee ID, chat ID, confirmation ID or tool access. Use fictional issue data.
A missing provider configuration or a connection failure leaves the draft pending.

Example for an existing employee chat with a pending review:

```python
preview = chat.pending_preview()
if preview:
    result = chat.respond_to_text(
        confirmation_id=preview["confirmation_id"],
        text="Yes, but change the title to VPN drops hourly.",
    )
    print(result)
```

The expected result is a revised preview with a new confirmation ID. The LLM
returns one of four decisions and a list of requested field changes. Python
validates edits against `TicketDraft` and retains fields outside the edit.
For a write, Python also checks the whole reply for a short, explicit approval
such as “yes”, “yes, go ahead”, or “create this ticket”. Other approval wording
can prompt for a plain “yes”. An unclear reply retains the same pending review.

Run the deterministic workflow tests using temporary databases and simulated
provider responses:

```sh
.venv/bin/python -m unittest discover -s tests -p test_ticket_confirmation.py -v
```

For a live three-turn walkthrough, configure the provider and model above, then run:

```sh
ASKIT_LIVE_TEST=1 .venv/bin/python -m unittest discover -s tests -p test_ticket_confirmation.py -k test_live_ticket_review -v
```

The walkthrough uses a fictional draft in a temporary SQLite database. It prints
the workflow response and ticket count after each turn and checks for counts of
0, 0 and 1. Selecting OpenAI sends up to three requests to your API account.

## Collect a ticket draft from conversation

Call `chat.collect(message)` on a `TicketConfirmation` for the selected employee
and thread. A `needs_details` result contains the saved fields and one question.
Show the question and pass the employee's next answer to the same method. The
SQLite checkpoint restores the known fields and last question across restarts.

The model proposes field updates and a question topic. Python checks the fields
against `TicketDraft` and asks only about a missing required detail. Device and
error code are optional. An `awaiting_confirmation` result is the existing review
preview. Display it and pass the next reply to `respond_to_text()` with its
confirmation ID. Collection itself creates no ticket.

Run the collection tests from the project root:

```sh
.venv/bin/python -m unittest discover -s tests -p test_ticket_intake.py -v
```

For a live walkthrough with fictional data and the configured provider:

```sh
ASKIT_LIVE_TEST=1 .venv/bin/python -m unittest discover -s tests -p test_ticket_intake.py -k test_live_ticket_collection -v
```

## Ask for a ticket's status

Call `lookup_ticket_status(question, employee_id=...)` from
`askit_desk.agents.ticket_lookup`. The application supplies the selected employee.
For a recognized status request with one ID, Python extracts the ID directly.
If the employee asks for a status without an ID, AskIT asks which ticket to check.
The employee can paste the ID alone on the next turn, including a UUID. For other
phrasings the model can propose a tool argument. Python verifies that the exact
ID occurs in the employee’s message before executing the lookup. The chat displays
the stored status, title and description for a ticket owned by the selected profile.

Run the single live example with your configured provider and a temporary database:

```sh
ASKIT_LIVE_TEST=1 .venv/bin/python -m unittest discover -s tests -p test_ticket_lookup_tool.py -k test_live_ticket_status -v
```

## Ask the Knowledge Agent

Call `answer_knowledge_question(question)` in `askit_desk.agents.knowledge`.
The first node asks the model to call `knowledge_search` and runs it against
the configured backend. The answer node sends the retrieved passages back as
the tool result. The model selects relevant sentences from one article.
Python assembles those sentences and attaches the citation from the index.
An empty search returns a short no-evidence response.

In the same chat, a question such as “According to that guide, when does my
VPN password expire?” can refer to the immediately preceding cited answer.
The supervisor receives that turn’s question, displayed answer and article ID.
The model sets `use_previous_article` when it interprets the question as referring
to the guide. Python takes the `article_id` from the previous citation and applies
it as a search filter in either backend. The search can find another chunk or PDF
page in that article. If the retrieved passages do not support an answer, AskIT
reports that it could not find the information in the cited guide.

For a demo, first ask “Does the company VPN use my work account password?” and
then “According to that guide, after exactly how many days does it expire?”
The seeded guide `KB-VPN-002` covers password reset and gives no expiry period.
The shorter “After how many days does it expire?” also reaches the supervisor
with the previous answer. Whether it searches just that guide or treats the
question as a broader IT query depends on the model’s interpretation. A fresh
IT topic can search across articles. Existing indexes already store `article_id`;
this follow-up feature requires no migration or rebuild.

Run the VPN example against the local indexes with your configured model:

```sh
ASKIT_LIVE_TEST=1 .venv/bin/python -m unittest discover -s tests -p test_knowledge_agent.py -k test_live_vpn_guidance -v
```

A successful example makes two model requests. When using OpenAI, the question
and retrieved article passages are sent to the configured API.

## Route a chat message through the Supervisor

The application calls one function per turn. Supply the employee from the
selected profile and the thread from the open chat:

```python
from askit_desk.agents.supervisor import handle_message

result = handle_message("What's the status of ticket T123?", employee_id="A", thread_id="chat-1")
```

The parent LangGraph maps a typed route to a handler. `knowledge` answers factual
and troubleshooting questions, `ticket_lookup` checks status, `ticket_create`
collects a draft, `ticket_review` handles the employee’s response to a preview,
and `preference` manages the employee’s saved troubleshooting style. When the
supervisor uses the classifier, it supplies the current message and relevant
context, such as a pending ticket question or the previous cited knowledge answer. Greetings, ambiguous requests, and
out-of-scope messages can end the turn without a business tool call.

Each specialist result includes its route. For either `awaiting_confirmation` or a duplicate review with
`status="needs_clarification"`, keep the displayed `confirmation_id` with
the prompt. Pass it to `handle_message(..., confirmation_id=...)` on the
employee's reply. A missing ID redisplays the pending preview for approval;
a stale ID returns `stale_confirmation`. The `ticket_review` node uses the
existing approval checks and creation tool.

Run the live status example with the configured provider and a temporary
database containing a fictional T123:

```sh
ASKIT_LIVE_TEST=1 .venv/bin/python -m unittest discover -s tests -p test_supervisor.py -k test_live_supervisor_lookup -v
```
