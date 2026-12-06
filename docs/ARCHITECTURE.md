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
        DRY -. "VERIFIER=on" .-> VER{Review call<br/>can only reject}
        VER -. "rejected: one more fix" .-> FIX
        RULES[Rule candidates<br/>HYBRID=on, max 3] -.-> DIAG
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
    PROV --> DIRECT[DirectProvider<br/>Anthropic · OpenAI · OpenAI-compatible · Ollama · Gemini<br/>reply schema enforced]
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

## Optional accuracy features

Four features, each behind its own flag and **off by default** until measured
(`eval/ablation.py`). The rule that governs all of them: a feature may add a check or help
the model pass the existing ones, never weaken one. Every final answer still goes through the
citation checks and the dry run; the vote and the verifier can reject a fix, never approve
one that failed validation.

| Flag | Default | What it adds | Extra model calls |
|---|---|---|---|
| `TOOL_HINTS=on` | off | near-miss notes on empty lookups | none |
| `HYBRID=on` | off | rule candidates in the diagnose prompt | none (longer prompt) |
| `VOTES=3` | 1 | three diagnosis samples, majority required | +2 per ticket, plus their retries |
| `VERIFIER=on` | off | a review of each dry-run-valid fix | +1 per valid fix, +1 fix and review if rejected |

### Tool hints (`TOOL_HINTS`)

A model that guesses a name slightly wrong (a job called `MONTH_END_CLOSING_BATCH` when the
log is under `ZFI_MONTHEND_07`) gets "no log" and tends to give up. With hints on, an empty
lookup comes back with a note naming what does exist nearby (`backend/app/agent/hints.py`):

- `get_job_log`: the jobs with a log that day, closest name first, with status, start time
  and step user, plus other dates of similarly named jobs;
- `lookup_config` and `get_master_data`: the table's key fields and its nearest existing keys
  (shared key values first, then string similarity); an org-level master-data lookup without
  the full key is also told which key fields are missing. (A partial-key `lookup_config`
  already says, hints or not, that only a full-key lookup can prove a row is absent.)
- `get_idoc_status`: the numerically closest IDocs with partner, message type and status;
- `get_user_authorizations`: the closest existing user names (USR02 keys).

Hints are notes, not evidence records: they have no ID, so they can't be cited, and the
citation checks are unchanged. Every hint says so in its text.

### Hybrid rules and model (`HYBRID`)

`heuristics.candidates()` runs every rule of the rule set (not just the first that fires) on
the evidence the tools returned, and keeps up to three candidate diagnoses, each with its
category, object, cited records, rationale and change set. A candidate whose object no tool
returned is dropped: the same rule the model is held to. The candidates are shown in the
diagnose prompt as C1..C3, in the same E/O numbering as the evidence, and the reply schema
adds a confirm or reject verdict per candidate (with a citation) and `chosen_candidate`.

The model's own final diagnosis is then validated like any other. It may keep a candidate,
edit it (same object, different category, or a different object it names), or ignore them;
the report counts which path won per labelled category, and the pass rate on each path. A
kept or edited candidate's change set is offered to the fix step as suggestion `R1`, only if
it passes the dry run.

The rule set was written while looking at the legacy tickets, so hybrid scores on the legacy
split are inflated; every report and table says so. With the mock provider (which *is* the
rule set) hybrid measures nothing, and the ablation shows it as N/A.

### Diagnosis voting (`VOTES`)

The diagnosis is sampled N times at `VOTE_TEMPERATURE` (0.7), each sample with its own seed
(seed + 7919 × sample, where the provider supports seeds) and its own validation retries.
Each validated sample is reduced to (category, normalized object), or "escalate", or
"invalid". Then:

- **A strict majority** (more than N/2) wins. The base draft is the majority's most confident
  member; its citations become the union of the majority's citations, and the merged draft
  goes through the citation checks again. Anything short of unanimous multiplies the
  confidence by `VOTE_DISCOUNT` (0.85), so a split vote is more likely to fall under the
  escalation threshold. The fix step runs once, for the winner.
- **No majority** escalates, and the handover lists each sample's hypothesis with its
  confidence and evidence, so the consultant sees the competing theories.

The agreement ratio and every sample's answer are stored with the investigation; the report
gives accuracy by agreement level. All samples count against the call budget.

### Fix verifier (`VERIFIER`)

After a change set passes the dry run, one more call sees the diagnosis, the cited records
(error-like ones first, at most eight, numbered V1..Vn) and the dry-run diff. For each
record it says whether it is an *error* (a failure message, a cancelled job, an error status,
a failed authorization check) or *context* (reference data), and for each error whether the
change removes its cause, so that repeating the failed step wouldn't produce it again. The
fix is rejected if the reply isn't valid JSON, skips a record, leaves an error unexplained,
or finds no error at all. A rejected attempt is recorded as failed with the reviewer's notes,
and the notes are fed into one more fix attempt (within `FIX_ATTEMPTS`). A second rejection
escalates with the notes in the handover.

The first version asked whether the change touched the row each cited record was about. On
the first 20 Gemini dev tickets it rejected 8 of the 15 correct fixes it reviewed and caught
no wrong one (`eval/reports/20261206T041938Z-418285a-gemini-gemini-3.5-flash-lite-partial.md`):
an IDoc status or a cancelled job is logged on a different row from the configuration or
variant the fix changes. The current version separates errors from context and asks about
causes instead.

The verifier never sees a fix that failed the dry run, never raises confidence and has no
way to approve anything. The report scores its verdicts against the labels (in `eval/` only):
its catch rate (wrong fixes rejected) and false-rejection rate (correct fixes rejected).

## Phase 4 features

Each feature is behind a flag that is off by default (see [PROPOSAL.md](PROPOSAL.md) for the
reasoning and [DEMO.md](DEMO.md) for a walkthrough). None of them touches the validation path
except to add a check.

```mermaid
flowchart LR
    subgraph In["Ticket sources"]
        CON[Console]
        MAIL["Email<br/>POST /intake/email · .eml folder · Mailpit API"]
        SLACK["Slack events<br/>v0 HMAC, 300 s window"]
        AUD["Config auditor<br/>6 rule families, no model"]
    end
    MAIL & SLACK -. "INTAKE=on" .-> RTK[(runtime_tickets<br/>T-8001 up, one per message)]
    AUD -. "AUDITOR=on · one click" .-> RTK
    CON --> INV
    RTK --> INV[Investigator]

    LIB[(fix library<br/>approved + rolled back)] --> MEM["BM25 memory<br/>top 3, ≥2 shared terms"]
    MEM -. "MEMORY=on: memory:FIX-… records" .-> INV
    INV --> CHK{"Citation checks<br/>+ every sentence needs<br/>current evidence"}
    CHK --> DRY{Dry run}
    DRY --> BR["Blast radius<br/>dependency map · rules TOML"]
    BR -. "BLAST_RADIUS=on" .-> GATE{"High risk?<br/>typed APPROVE T-… + comment"}
    GATE --> APPLY[Applier]
    APPLY --> LOG[(append-only audit log)]
    APPLY --> LIB
    LOG --> OUT["/dashboard · /outcomes.csv<br/>simulated rows flagged"]

    subgraph Land["Landscape (synthetic)"]
        S4[S/4 tables]
        PLAN["PLAN_* · lookup_planning"]
        WMS["WMS_* · lookup_wms"]
    end
    INV -. read .-> Land
```

| Piece | Where | Guardrail |
|---|---|---|
| Memory | [`backend/app/memory.py`](../backend/app/memory.py) | a sentence citing only memory, or evidence made only of memory, is rejected |
| Blast radius | [`backend/app/deps.py`](../backend/app/deps.py), [`config/blast_radius.toml`](../config/blast_radius.toml) | the API returns 422 for a high-risk approval without the phrase and a comment |
| Dependency map | [`data/deps_map.py`](../data/deps_map.py) | validated against the rows; a reference must point at a key field |
| Outcomes | [`backend/app/outcomes.py`](../backend/app/outcomes.py), [`config/outcomes.toml`](../config/outcomes.toml) | read-only; hours saved is labelled an estimate; simulated rows are counted and bannered |
| Auditor | [`backend/app/auditor.py`](../backend/app/auditor.py), [`config/auditor.toml`](../config/auditor.toml) | findings only cite rows; fixes are dry-run checked and applied only through a ticket |
| Cross-system | [`backend/app/agent/tools.py`](../backend/app/agent/tools.py), [`data/cross_gen.py`](../data/cross_gen.py) | tools exist only when the data does; run logs are read-only |
| Intake | [`backend/app/intake.py`](../backend/app/intake.py) | Slack signature checked; duplicates by Message-ID / event ID; secrets from env only |

**Eval for these features.**
- Memory is rebuilt from nothing in each run. A simulated approver
  ([`eval/oracle_approver.py`](../eval/oracle_approver.py)) approves correct fixes and rolls back
  wrong ones.
- The auditor is scored for precision and recall on a seeded landscape with planted problems and
  decoys ([`eval/auditor_eval.py`](../eval/auditor_eval.py)).
- The cross-system and high-risk tickets have their own splits (`cross_dev`, `cross_test`,
  `risk_dev`) in `data/gen-phase4/`, so the phase 3 dev and test comparisons are unchanged.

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
- **Feature ablation.** `eval/ablation.py run` replays a split under cumulative configs
  (baseline, + hints, + hybrid, + voting, + verifier), with every flag set explicitly, and
  writes a comparison with deltas against the baseline; `compare` does the same from existing
  reports. It reports numbers only: defaults change only when a person decides they should.
- **Free tiers and long runs.** Each ticket's result is checkpointed as it finishes. A run
  stopped by a daily quota (Gemini's 429 names a per-day quota) or by `--max-calls` (a budget
  per session) writes a report marked partial; `--resume <run-id>` continues it, at the same
  commit only, and the report lists every session with its dates, calls, load average and the
  Ollama models loaded, so a run spread over days says so. Before starting, the replay prints
  the expected and worst-case number of model calls.
- **Cassettes.** `--record` saves every reply under a hash of its prompt; `--cassette` replays
  one with no model, and CI replays the recorded legacy qwen2.5:7b run (direct Ollama, 8,192-token
  context) against `eval/baseline.json`. A prompt change makes the replay stop with a cassette
  miss: re-record with `make cassette` (needs Ollama) and update the baseline in the same
  commit. The first cassette was a llama3.1:8b run through the router (4,096-token context); it
  was retired when the phase 3 prompts changed, since llama3.1:8b is no longer evaluated.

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
