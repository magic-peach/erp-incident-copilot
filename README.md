# ERP Incident Copilot

[![CI](https://github.com/magic-peach/erp-incident-copilot/actions/workflows/ci.yml/badge.svg)](https://github.com/magic-peach/erp-incident-copilot/actions/workflows/ci.yml)

An AI agent for SAP-style L1/L2 support tickets. It reads a ticket, investigates the system with
read-only tools (job logs, short dumps, config tables, SU53 checks, IDoc status, master data),
names the root cause with every claim tied to a cited record, and proposes a minimal structured
fix with a confidence score. Nothing changes until a consultant approves the fix in the console.
The fix is then applied with a stored diff and a one-click rollback. A replay evaluation scores
the agent against ground truth for all 25 tickets.

> [!IMPORTANT]
> **All data is synthetic.** The company, users, vendors, materials, tickets, config tables and
> logs were made up for this demo (see [data/README.md](data/README.md)). This project does not
> connect to SAP or any real system. Table and transaction names follow SAP conventions only so
> the tickets read realistically.

![Screenshot of the ticket detail page](docs/screenshot.png)

![Demo: investigate, open evidence, approve, roll back](docs/demo.gif)

## What it does

- **Investigates instead of pattern-matching.** Five tickets describe a misleading symptom (a
  "memory problem" that is really a locked batch user, a "closed period" that is really a
  deleted account-determination entry). The agent has a budget of 8 tool calls to find the
  real cause.
- **Cites everything.** Each sentence of the root cause cites a record ID such as
  `config:T001K/BWKEY=1100#absent` or `log:SM37/ZFI_PERIOD_CLOSE/2026-11-28#L3`. A diagnosis
  that cites something no tool returned is rejected and retried, and a second failure escalates.
  In the console each citation is a chip that opens the exact log line or table row.
- **Proposes small, structured fixes.** Fixes are `insert_row`, `update_row` or `add_auth_value`
  operations, never code. They are dry-run first, so you approve an actual row diff.
- **Knows when to stop.** Below 0.6 confidence, or when the evidence isn't there, it escalates
  with a handover note for an L2 consultant.
- **Applies safely.** Fixes are applied only after approval, and only to a working copy of the
  landscape. The diff and rollback plan are stored first, and every action goes to an
  append-only audit log.

## Quickstart

Requirements: Python 3.11+, Node 20+, make.

```bash
make setup   # venv + backend deps, npm ci
make dev     # API on :8000, console on http://localhost:3000
make eval    # replay all 25 tickets, writes eval/report.md
make test    # backend tests
```

The default provider is the deterministic `mock`, so all of this works without API keys.
`make reset` throws away applied fixes, proposals and the audit log.

With Docker: `docker compose up --build` (mock or direct provider; see the note in
`docker-compose.yml`).

## Plugging in the MCP inference router

Model calls go through [mcp-inference-router](https://github.com/magic-peach/mcp-inference-router),
an MCP server that routes each completion to the best backend (OpenAI, Anthropic, Groq or a local
Ollama model) with failover, circuit breaking and a cost budget. The agent spawns it over stdio
with the official `mcp` Python SDK and calls its `route_completion` tool.

```bash
# 1. Build the router
git clone https://github.com/magic-peach/mcp-inference-router
cd mcp-inference-router && cargo build --release

# 2. Point the copilot at it (in .env, or exported)
LLM_PROVIDER=router
ROUTER_BIN=/path/to/mcp-inference-router/target/release/mcp-inference-router
ROUTER_CONFIG=/path/to/router.toml   # absolute path
GROQ_API_KEY=...                     # whichever keys your router config uses

# 3. Run
make dev            # or: make eval PROVIDER=router
```

For a key-free local run, use [`config/router.ollama.toml`](config/router.ollama.toml) (one
Ollama backend, `llama3.1:8b`). The router's API keys are passed through to its process; nothing
else from your environment is.

Without the router binary, `LLM_PROVIDER=router` falls back to `DirectProvider` if
`ANTHROPIC_API_KEY` (or `OPENAI_API_KEY` with `DIRECT_API=openai`) is set. Set
`LLM_PROVIDER=direct` to use it explicitly. See [.env.example](.env.example) for every setting.

## Free models

Everything runs without a paid key. Three ways, from most to least private:

**Local, through the router** (`config/router.ollama.toml`, llama 3.1 8B): see above. The
router doesn't pass temperature, a reply schema or Ollama's context size yet
([docs/ROUTER_FOLLOWUPS.md](docs/ROUTER_FOLLOWUPS.md)), so these runs use Ollama's defaults.

**Local, direct** (qwen2.5 7B, or any Ollama model). The copilot talks to Ollama itself, with
the reply schema as Ollama's `format`, temperature 0 and a fixed seed:

```bash
ollama pull qwen2.5:7b
make qwen-eval SPLIT=dev RUNS=1     # DIRECT_API=ollama DIRECT_MODEL=qwen2.5:7b OLLAMA_NUM_CTX=8192
```

qwen2.5 7B was picked over 14B because 14B doesn't fit next to everything else in 18 GB of
unified memory.

**Gemini free tier** (`gemini-3.5-flash-lite` by default, `GEMINI_MODEL` to change). The copilot
calls Gemini's OpenAI-compatible endpoint with a JSON schema
([docs](https://ai.google.dev/gemini-api/docs/openai)):

```bash
export GEMINI_API_KEY=...   # from https://aistudio.google.com/apikey; never commit it
python eval/replay.py --split dev --provider gemini --max-calls 220
python eval/replay.py --resume <run-id> --max-calls 220     # the next day, at the same commit
```

The free tier limits requests per minute and per day. Google doesn't publish the numbers for
every model, so `GEMINI_RPM` (15) and `GEMINI_RPD` (500) are unverified defaults (see
`config/pricing.toml`); the client paces itself to them, waits out a per-minute 429 (using the
delay Google sends), and stops cleanly on a per-day 429. A run that stops is checkpointed per
ticket and resumed with `--resume`; its report lists each session, so a run spread over
several days says so. Gemini runs aren't seeded: the endpoint has no seed parameter.

**Feature flags.** `TOOL_HINTS`, `HYBRID`, `VOTES` and `VERIFIER` (all off by default) are
described in [ARCHITECTURE.md](docs/ARCHITECTURE.md#optional-accuracy-features).
`eval/ablation.py` measures them:

```bash
python eval/ablation.py run --provider direct --split dev        # with the qwen env above
python eval/ablation.py run --provider mock --split dev --configs baseline hints hybrid
python eval/ablation.py compare eval/reports/A.scores.json eval/reports/B.scores.json
```

> **Rules inflate legacy scores.** The rule set (the mock provider, and HYBRID=on) was
> written while looking at the legacy tickets, so any score that uses it is inflated on the
> legacy split. Compare on dev; test is run once, after the defaults are chosen.

## Evaluation

`eval/replay.py` runs the agent over every ticket and compares the result with
`data/ground_truth.json`, which only the eval reads. A ticket passes if the agent finds the right
root-cause category, the exact object and the right fix type, or escalates a ticket that should be
escalated.

Three providers were run over all 25 tickets (1 run each, 2026-12-05). Reports:
[`eval/report.md`](eval/report.md) (mock),
[`eval/report-router-ollama.md`](eval/report-router-ollama.md) (llama3.1:8b) and
[`eval/report-router-groq.md`](eval/report-router-groq.md) (Groq, partial record: see below).

| Metric | Mock provider (rules) | llama3.1:8b via router (local Ollama) | gpt-oss-120b via router (Groq) |
|---|---|---|---|
| Tickets passed | 96% (24/25) | 12% (3/25) | 24% (6/25) |
| Tickets with no model answer (provider errors) | 0 | 0 | 8 |
| Root-cause category accuracy | 96% (24/25) | 12% (3/25) | 24% (6/25) |
| Exact root-cause object (fixable tickets) | 96% (22/23) | 4% (1/23) | 30% (7/23) |
| Escalation precision | 100% (2/2) | 9% (2/23) | 0% (0/10) |
| Escalation recall | 100% (2/2) | 100% (2/2) | 0% (0/2)* |
| Cited evidence IDs that exist | 100% (51/51) | 100% (5/5) | 100% (20/20) |
| Cited evidence that is relevant | 94% (48/51) | 80% (4/5) | 90% (18/20) |
| Mean tool calls per ticket | 3.7 | 5.4 | 3.2 |
| Model-call latency p50 / p95 | n/a | 8917 ms / 20540 ms | not recorded |
| Router failovers | n/a | 0 | not recorded |

\* Both escalation tickets were among Groq's 8 provider errors, so they never reached the model.

How to read this:

- **The mock score is not a model score.** The mock provider is a rule set written by the same
  person as the dataset. It never sees the ground truth, but 24/25 only shows that tools,
  citations, change-set validation and scoring work end to end. Its one failure (T-1204) is a
  deliberate decoy that the rules fall for.
- **The 8B model mostly escalates, and that is the guard working.** 21 of its 23 fixable tickets
  were escalated after two rejected diagnoses (77 rejected diagnoses in total). The problems
  found in those diagnoses and in the planner's replies were real errors: change sets with the
  wrong keys or fields (31), a root-cause object that wasn't a returned record (16), invalid JSON (14), cited IDs no tool had returned (9), and attempts to
  edit the change log or transport tables (6). None of those reached a consultant as a
  proposal, which is why every ID it did cite exists. Escalation recall of 100% is not a
  strength here, because it escalated almost everything.
- **gpt-oss-120b on Groq does better where it got an answer: 6 of 17.** It passed all five
  authorization tickets, including T-1204, the decoy the mock rules fall for, and its cited
  evidence was relevant more often. It still struggles with jobs, interfaces and config
  tickets, mostly through rejected change sets. 8 tickets never got an answer, and those count as
  failures: gpt-oss sometimes tried a native tool call the request didn't declare (Groq returns
  HTTP 400), and the fallback model ([`config/router.groq.toml`](config/router.groq.toml)) hit
  the free tier's 1,000 output tokens per minute, so both circuit breakers opened. The planner
  prompt now tells the model the tools aren't function calls. A rerun with that change returned
  no more tool-call errors, but it reached the free tier's 200,000-token daily limit after 8
  tickets, and it overwrote this run's full report (details in the report file). A complete
  rerun on a paid tier, or on OpenAI or Anthropic, is the next thing to do.

## Phase 4 features (off by default)

Each is behind a flag and stays off until a real run measures it. Details are in
[docs/PROPOSAL.md](docs/PROPOSAL.md), and a ten-minute walkthrough is in
[docs/DEMO.md](docs/DEMO.md).

| Flag | What it adds | Console |
|---|---|---|
| `MEMORY=on` | similar past fixes (rolled-back ones as negatives) as citable `memory:FIX-…` records; current evidence is still required in every sentence | "Similar past fixes", `/fixes` |
| `BLAST_RADIUS=on` | processes, dependent rows, jobs, users and the rollback plan above each diff; high-risk approvals need a typed phrase and a comment | ticket page |
| `AUDITOR=on` | config findings with no ticket (QAS drift, SoD, locked job users, number ranges, …); one click makes a ticket | `/findings` |
| `INTAKE=on` | tickets from email (raw or an `.eml` folder) and signed Slack events, with one reply each, written to `runtime/intake/outbox/` by default; opt-in local inbox via `docker compose --profile email` (Mailpit, pinned, 127.0.0.1 only) and `SMTP_HOST` / `MAILPIT_API` | source badge |
| (always) | outcomes from the audit log, with CSV export; hours saved is labelled an estimate | `/dashboard` |
| (data) | planning and WMS systems with their own tools, for incidents whose cause is in another system | — |

Measured so far: the auditor finds 8 of 8 planted problems and none of the 10 decoys on the
seeded dev variant ([report](eval/reports/20261206T072429Z-4a0d426-auditor-dev.md)). The
other features have no model runs yet.

## How it's built

| Part | Where |
|---|---|
| Read-only tools with evidence IDs | [`backend/app/agent/tools.py`](backend/app/agent/tools.py) |
| Agent loop (8-call budget) | [`backend/app/agent/investigator.py`](backend/app/agent/investigator.py) |
| Diagnosis + citation enforcement | [`backend/app/agent/reasoner.py`](backend/app/agent/reasoner.py) |
| Providers: router (MCP), direct, mock | [`backend/app/agent/providers.py`](backend/app/agent/providers.py) |
| Change-set dry run, diff, rollback plan | [`backend/app/fixes/planner.py`](backend/app/fixes/planner.py) |
| Approval-gated apply and rollback | [`backend/app/fixes/applier.py`](backend/app/fixes/applier.py) |
| Store, audit log, fix library | [`backend/app/store.py`](backend/app/store.py) |
| API | [`backend/app/main.py`](backend/app/main.py) |
| Console | [`frontend/`](frontend/) (Next.js App Router, TypeScript, Tailwind) |
| Replay evaluation | [`eval/replay.py`](eval/replay.py) |

Design decisions and a diagram are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Limitations

- **The landscape is a small, hand-built snapshot.** About 30 simplified tables and a few days of
  logs from one system. Real SAP systems have tens of thousands of tables, and the hard part of
  L2 work is often knowing which one to look at.
- **25 tickets is a small eval.** Treat the numbers as a smoke test of the design, not as
  evidence of accuracy on real tickets. The mock provider is a rule set written by the same
  person as the dataset, so its score shows that the pipeline works, not that a model is good.
- **Fixes are table edits.** Real fixes often go through customizing transactions, transports
  and change approval, not direct row writes. Some fixes here (removing a payment block,
  unlocking a technical user) are business decisions that need more context than an agent has.
- **No performance, code or business-process data.** Tickets about slowness or wrong report
  output can only be escalated.
- **Single user, no auth.** The console's "actor" field is free text.

## What production would need

- **Real system access:** read-only RFC/OData access (or a replicated read store) for job logs,
  dumps, change documents, authorization traces and IDoc monitoring, scoped per system and
  client.
- **Real ticket history:** past tickets with their resolutions, both to evaluate against and to
  seed the similar-fix lookup.
- **Change management:** fixes created as transport requests or customizing change records,
  routed through the customer's change-approval workflow (CAB, four-eyes) and imported through
  the landscape (DEV → QAS → PRD) instead of written directly.
- **Identity and segregation of duties:** real approver identities, approval rules per change
  type, and the agent's own technical user with display-only authorizations.
- **Operational guardrails:** PII handling for logs and master data, data residency, rate
  limits against production systems, and monitoring of agent accuracy over time.

## Roadmap

Planned next steps are in [docs/PROPOSAL.md](docs/PROPOSAL.md). The store already keeps approved
fixes in a queryable library (`fix_library`), which the console uses for "similar approved
fixes" and which a context graph would build on.
