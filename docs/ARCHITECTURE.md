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
        INV --> RSN[Reasoner<br/>structured diagnosis]
        RSN --> VAL{Citation and<br/>change-set checks}
        VAL -- "rejected: retry once" --> RSN
        VAL -- "ok / low confidence: escalate" --> STORE
        API --> APPLY[Applier<br/>approved only]
        APPLY --> PLAN[Planner<br/>dry run: diff + rollback]
        API --> STORE[(SQLite<br/>proposals · decisions<br/>append-only audit log<br/>fix library)]
    end

    TOOLS -. read .-> RT[(runtime/landscape<br/>working copy)]
    APPLY -- write --> RT
    SRC[(data/landscape<br/>pristine, never written)] -. copied once .-> RT

    INV & RSN --> PROV{Provider}
    PROV --> ROUTER[RouterProvider<br/>MCP stdio → mcp-inference-router]
    PROV --> DIRECT[DirectProvider<br/>Anthropic / OpenAI API]
    PROV --> MOCK[MockProvider<br/>deterministic rules]
    ROUTER --> LLMS[OpenAI · Anthropic · Groq · Ollama]

    EVAL[eval/replay.py] --> INV
    EVAL -. "only reader" .-> GT[(ground_truth.json)]
```

## Request flow

1. **Investigate.** The investigator gives the model the ticket, the tool catalogue and the
   evidence gathered so far, and asks for the next tool calls as JSON. It runs them until the
   model says it is done, the 8-call budget is spent, or a round adds nothing new. Duplicate calls
   are skipped. Every tool call is written to the audit log as it happens.
2. **Diagnose.** The reasoner sends the full evidence list and asks for a `Diagnosis` (see
   `backend/app/models.py`). The reply is validated (below); a rejected reply is retried once with
   the problems listed, and a second rejection becomes an escalation.
3. **Preview.** For a proposed fix, the planner dry-runs the change set on in-memory copies of
   the tables and stores the row-level diff and the inverse operations.
4. **Decide.** A consultant approves or rejects in the console. Approval triggers the apply.
5. **Apply / roll back.** The applier writes the change to `runtime/landscape` and records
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

The model gets one retry with the problems listed. After a second failure the ticket is
escalated with the validation errors in the handover note. The eval then checks every cited ID
again, from scratch, against the landscape (`ToolBox.resolve`), so citation validity is measured
independently of the guard.

The first run against a real model (llama3.1:8b) showed why the check matters: the model copied
an evidence ID from an example in the prompt. The guard rejected it, and the example values were
changed to ones that can't occur in the data.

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
