# Architecture

All data in this project is synthetic. Nothing connects to a real SAP system.

```mermaid
flowchart LR
    subgraph Console["Next.js approval console"]
        Q[Ticket queue] --> D[Ticket detail]
        D --> A[Audit log]
    end

    D -- "POST /tickets/:id/investigate" --> API
    D -- "POST /proposals/:id/decision<br/>POST /proposals/:id/rollback" --> API

    subgraph Backend["FastAPI backend"]
        API[API] --> INV[Investigator<br/>max 8 tool calls]
        INV --> TOOLS[Read-only tools<br/>SM37 · ST22 · SM21 · config<br/>SU53 · IDocs · master data]
        INV --> RANK[Evidence ranking<br/>top 40, 200 chars]
        RANK --> DIAG[Call 1: diagnose<br/>numbered evidence + objects]
        DIAG --> CVAL{Citation checks}
        CVAL -- "rejected: retry (2 tries)" --> DIAG
        CVAL -- ok --> FIX[Call 2: fix<br/>schema · current row · history<br/>landscape suggestions]
        FIX --> DRY{Dry run}
        DRY -- "failed: retry (3 tries)" --> FIX
        DRY -- "ok / low confidence: escalate" --> STORE
        API --> APPLY[Applier<br/>approved only]
        APPLY --> PLAN[Planner<br/>dry run: diff + rollback]
        API --> STORE[(SQLite<br/>proposals · decisions<br/>append-only audit log<br/>fix library)]
    end

    TOOLS -. read .-> RT[(runtime/landscape<br/>working copy)]
    APPLY -- write --> RT
    SRC[(data/landscape<br/>pristine, never written)] -. copied once .-> RT

    INV & DIAG & FIX --> PROV{Provider}
    PROV --> ROUTER[RouterProvider<br/>MCP stdio → mcp-inference-router]
    PROV --> DIRECT[DirectProvider<br/>Anthropic · OpenAI · OpenAI-compatible · Ollama<br/>reply schema enforced]
    PROV --> MOCK[MockProvider<br/>deterministic rules]
    ROUTER --> LLMS[OpenAI · Anthropic · Groq · Ollama]

    EVAL[eval/replay.py<br/>legacy · dev · test splits] --> INV
    EVAL -. "only reader" .-> GT[(ground_truth.json<br/>data/ and data/gen/)]
```

## Request flow

1. **Investigate.** The investigator gives the model the ticket, the tool catalogue and the
   evidence gathered so far, and asks for the next tool calls as JSON. It runs them until the
   model says it is done, the 8-call budget is spent, or a round adds nothing new. Duplicate calls
   are skipped. Every tool call is written to the audit log as it happens.
2. **Diagnose (call 1).** The reasoner ranks the evidence, shows the top 40 records as a
   numbered list (E1..En) and every candidate object as a second list (O1..Om), and asks for a
   draft diagnosis: cause with `[E3]` citations, category, `root_cause_object_index`, confidence,
   or an escalation. No fix yet. The numbers are mapped back to exact IDs and the draft is
   validated (below); a rejected draft is retried with the problems listed (`DIAGNOSE_ATTEMPTS`,
   default 2), then escalated.
3. **Fix (call 2).** For a draft that doesn't escalate, a second call writes the change set. It
   sees the target table's schema, the row as it is (or that it is absent), related rows, the
   object's CDHDR/E070 history, the writable tables and up to three suggestions computed from
   the landscape. The change set is dry-run; a failure is fed back verbatim and retried
   (`FIX_ATTEMPTS`, default 3). If none passes, the ticket is escalated with the diagnosis and the
   dry-run errors in the handover. Then the confidence threshold (0.6) applies.
4. **Preview.** For a proposed fix, the planner dry-runs the change set on in-memory copies of
   the tables and stores the row-level diff and the inverse operations.
5. **Decide.** A consultant approves or rejects in the console. Approval triggers the apply.
6. **Apply / roll back.** The applier writes the change to `runtime/landscape` and records
   when and by whom. Rollback runs the stored inverse operations.

## Design decisions

### Read-only investigation

The agent's tools can only read. They open files for reading and nothing else, and a test hashes
the whole landscape before and after calling every tool. The only code that writes landscape
tables is `fixes/applier.py`, and it runs only after a human approves. This mirrors how
production access should be split: broad read access for diagnosis (SM37, ST22, SE16, SU53),
and changes that go through a separate, gated path.

Each record a tool returns carries a stable evidence ID built from the source and the key
(`config:T001K/BWKEY=1000`, `log:SM37/ZFI_PERIOD_CLOSE/2026-11-28#L3`). A lookup that finds
nothing returns an explicit `#absent` record, so "this row is missing" is citable evidence
like any other.

### Citation enforcement

An LLM that explains a production incident will sometimes cite things that aren't there. The
reasoner rejects a diagnosis when:

- any cited ID was not returned by a tool in this investigation;
- a sentence of the root cause has no `[evidence-id]` citation;
- the root-cause object isn't the object of a returned record (so the object can't be invented
  either);
- the change set doesn't apply to the current landscape (unknown table, wrong key, an `old`
  value that doesn't match, a row that already exists).

The model gets the problems listed and tries again (two diagnosis attempts, three fix
attempts). When it runs out of attempts the ticket is escalated with the validation errors in
the handover note. The eval then checks every cited ID
again, from scratch, against the landscape (`ToolBox.resolve`), so citation validity is measured
independently of the guard.

The first run against a real model (llama3.1:8b) showed why the check matters: the model copied
an evidence ID from an example in the prompt. The guard rejected it, and the example values were
changed to ones that can't occur in the data.

### Two calls, numbered lists, and why no check was loosened

Phase 1 asked for the diagnosis and the change set in one reply. A small model failed that
in ways the checks caught but couldn't help with: it copied long evidence IDs with typos,
named objects slightly wrong, invented key fields for tables it had never seen, and tried to
insert into CDHDR. Phase 2 changes what the model is asked, not what it is allowed:

- **Numbered lists.** The prompt numbers the evidence (E1..En) and the candidate objects
  (O1..Om); the model answers `[E3]` and `root_cause_object_index: 2`. `agent/refs.py` maps the
  numbers back to exact IDs *before* validation, so the citation checks run unchanged on real
  IDs. A number outside a list is itself a validation problem. The old string fields still work.
- **Two calls.** Diagnosis and fix are separate prompts with separate retry budgets, so a good
  diagnosis isn't thrown away because its change set had the wrong key, and each prompt is
  shorter and more focused.
- **Fix context.** The fix call sees the target table's schema (`Landscape.schema_for`: key
  fields, columns, one real row), the current row or its absence, related rows, the CDHDR and
  E070 history of the object, and which tables may be written (`writable_tables`; CDHDR and E070
  are read-only).
- **Suggestions.** `fixes/suggest.py` computes up to three candidate change sets from the
  landscape without a model: revert the change document that set the current value, restore a
  deleted row from its change document, add the value SU53 says was checked, copy a sibling
  row, or restore a flag to the value most rows share. Every suggestion is dry-run before it is
  shown, and labelled as an option. The model may pick one by ID, edit it or ignore it; the dry
  run checks the answer either way, and the report says how often the valid fix matched one.
- **Structured output.** Every prompt carries the JSON schema of its reply. `DirectProvider`
  enforces it where the API can (Anthropic forced tool call, OpenAI-style `response_format`
  with `json_schema` then `json_object`, Ollama `format`), at temperature 0. The router's
  `route_completion` has no schema parameter, so router calls rely on the prompt and the
  `parse_json_object` fallback.

What did *not* change: invented IDs, uncited sentences, objects that no returned record
points at, change sets that don't dry-run, writes to read-only tables and the confidence
threshold are all still rejected or escalated exactly as before. Loosening any of them would
raise the pass rate by letting wrong or unsupported fixes through to a consultant, which is the
failure this tool exists to prevent. The goal was to make it easier to pass the checks
honestly.

### Evidence ranking

An investigation can return hundreds of records (whole role menus, every row of a config
table). `agent/evidence_rank.py` scores each record on plain features (it names a code from the
ticket; it reads like an error or is an `#absent` row; it is dated within a day or three of the
ticket; it is a change document or transport, or a row one of them points at) and keeps the top
`EVIDENCE_TOP_K` (40), each cut to 200 characters. Records the model already cited are always
kept, so a retry can't lose them. Prompt token counts are recorded on every call.

### Human-in-the-loop apply

The agent never changes anything by itself. A proposal has a status (`proposed`, `escalated`,
`approved`, `rejected`, `applied`, `apply_failed`, `rolled_back`), and the applier refuses to
act unless the **stored** decision for that proposal is `approve`. It reads the decision from the
database itself rather than trusting its caller. Escalated proposals can't be approved at all.
Change sets are structured operations (`insert_row`, `update_row`, `add_auth_value`) against
known tables. They are never free-form code, and `delete_row` is only allowed inside rollback
plans. IDoc and log tables are history, so they can't be changed.

Anything under a confidence of 0.6, or without enough evidence, is escalated with a handover note
for an L2 consultant: what was checked, the working hypothesis if there is one, and the key
evidence.

### Rollback

Before anything is written, the planner computes the diff and the rollback plan (the inverse
operations in reverse order), and the applier stores both. Writes to several tables are
all-or-nothing: if one fails, the tables already written are restored. Rollback first checks that
each touched row still looks exactly the way the apply left it. If someone has changed it since,
the rollback refuses and asks for a manual fix instead of overwriting their change. Approved
fixes go to `fix_library`, and a rollback marks them so they stop showing up as precedent.

All of this runs on a copy of the landscape in `runtime/`. The data in `data/` is never
written, and the applier refuses to point at it.

### Audit log

Every investigation start and end, tool call, decision, apply, failed apply and rollback is
appended to `audit_log` with a timestamp and actor. SQLite triggers reject `UPDATE` and `DELETE`
on that table, so the log is append-only at the storage level, not just by convention.

### Why model calls go through the router

The agent makes several model calls per ticket (plan rounds plus diagnosis), and the right model
differs by step and by budget. Routing every call through
[mcp-inference-router](https://github.com/magic-peach/mcp-inference-router) keeps that decision
out of the agent:

- **One interface, many backends.** The agent calls a single MCP tool, `route_completion`. Moving
  from a local Ollama model to Groq, OpenAI or Anthropic is a router config change.
- **Failover and circuit breaking.** A provider outage during a ticket queue run degrades to the
  next backend instead of failing the investigation. The router reports failovers per call, and
  the eval report shows them.
- **Cost and latency control.** The router scores backends on cost, p95 latency and error rate,
  enforces a daily budget, and records spend, which matters when an agent runs over a whole
  ticket backlog.
- **Observability.** Each call returns the backend, model and latency, which the agent stores per
  proposal and the eval aggregates into p50/p95.

The `DirectProvider` exists for setups without the router binary, and `MockProvider` makes tests
and CI deterministic and key-free.

## Evaluation design

- **Three splits.** `legacy` is the original 25 hand-written tickets. `dev` and `test` are 60
  tickets each, generated by `data/generate.py` from 18 fault templates plus 4 kinds of
  unsolvable ticket, with a fixed seed. About 20% describe a misleading symptom (with a decoy in
  the logs that fits the wrong theory) and about 8% should be escalated. The split is stratified
  by template. The generator validates every ticket before writing anything: the labelled object
  exists or is provably absent, the expected change set passes the dry run, and every key
  evidence ID resolves. CI regenerates the set and fails if it differs from what is committed.
- **Isolation.** Only `eval/` reads labels; a test fails if any module under `backend/app`
  mentions them. Prompt examples come from dev tickets only (listed in `EXAMPLE_TICKETS` and
  flagged in reports); another test fails if a test-split ID or code appears in the prompts.
  The test split is meant to be run once per model, after the dev work is done.
- **Repeated runs.** `--runs N --seed S` runs the split N times (seed S+r-1, passed as
  `LLM_SEED`); every metric is reported as the mean with the min and max of the per-run rates,
  with each ticket's pass frequency and the tickets that flip.
- **Stages.** Each ticket is scored per stage: did the investigation collect the labelled record
  and key evidence; was the draft diagnosis right (overall, and given good evidence); did a fix
  pass the dry run, and on which attempt; does it equal the labelled change set or at least make
  the labelled kind of change to the labelled row.
- **Oracle evidence.** `--oracle-evidence` skips the investigation and hands the model the
  labelled records plus a fixed number of decoy rows, to measure diagnosis and fix on their own.
  It is eval-only and labelled as such in every report.
- **Calibration and threshold.** Reports give the expected calibration error of the draft
  confidence; `eval/threshold.py` sweeps the threshold over saved dev runs. It reports only; the
  default stays 0.6.
- **Failures.** Validation rejections are grouped by kind; provider errors (429, 400, timeouts)
  are counted apart from model mistakes but still count as failed tickets.
- **Cost.** Prompt and completion tokens per call and per ticket, priced from
  `config/pricing.toml` (each price with its source and date) or the router's own figure. A
  model without a price shows an unknown cost, never an estimate.
- **Reports.** Every run writes `eval/reports/<timestamp>-<commit>-<provider>-<model>.md`, its
  scores and its investigations, and is never overwritten; `eval/reports/INDEX.md` lists them
  all. The commit is marked `-dirty` if code or data had uncommitted changes.
- **Cassettes.** `--record` saves every reply under a hash of its prompt; `--cassette` replays
  one with no model, and CI replays the recorded legacy llama run against `eval/baseline.json`.
  A prompt change makes the replay stop with a cassette miss: re-record with
  `make cassette` (needs Ollama and the router) and update the baseline in the same commit.

## Extension points

These are the hooks for the features in [PROPOSAL.md](PROPOSAL.md):

- `fix_library` stores every approved fix with category, root-cause object, table and change
  set. `Store.similar_fixes()` already serves "similar approved fixes" in the console, and the
  same table is where a context graph would start.
- `Planner` produces row-level diffs before anything is applied. Blast-radius analysis would add
  "who else reads this row" to that preview.
- The audit log and proposal statuses already record outcome and time to resolution per ticket,
  which is what an outcomes dashboard would read.
- Tools are plain methods registered in `ToolBox`. A tool per system (for cross-system incidents)
  or a scheduled config check (the auditor) plugs in there.
