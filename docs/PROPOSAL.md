# What I'd build at Dodge

All data is synthetic, and nothing here connects to a real SAP system, mailbox or Slack
workspace. Each feature below is built and tested with the mock provider. Each is behind a flag
that is **off by default** until a real run measures it. A number appears here only if a report in
[`eval/reports/`](../eval/reports/INDEX.md) produced it.

The rule from the earlier phases still holds: a feature may add a check or help the model pass
the existing ones, but it never weakens one. Every fix still goes through the citation checks,
the dry run and a human approval.

| Feature | Flag | Status |
|---|---|---|
| Learning from approved fixes | `MEMORY=on` | built; model runs not done yet |
| Blast-radius analysis | `BLAST_RADIUS=on` | built; 4 high-risk dev tickets, model runs not done yet |
| Outcomes dashboard | always on (read-only) | built; demo data is labelled simulated |
| Proactive config auditor | `AUDITOR=on` | built; measured on a seeded dev variant (below) |
| Cross-system incidents | tools appear when the data has them | built; 24-ticket set, model runs not done yet |
| Email and Slack intake | `INTAKE=on` | built; tested with fake payloads only |

## 1. A context graph that learns from approved fixes

**Problem.** L2 teams solve the same incident shapes again and again. The second time should be
faster, but a past fix can also be the wrong fix, and that is just as useful to know.

**What is built.** Every approved fix goes into the fix library with its ticket text, root-cause
object, change set and outcome. A fix that is later rolled back stays in the library and is
marked as a negative example. With `MEMORY=on`, BM25 over that library (in-house, no new
dependency) finds the three most similar past fixes. The agent receives them as citable records
such as `memory:FIX-0007`, and each rolled-back fix carries "ROLLED BACK: did not resolve the
problem".

**Guardrails.**
- `check_citations` rejects a root-cause sentence that cites only memory. Every sentence also
  needs current evidence from the landscape.
- A diagnosis whose evidence is only memory records is rejected.
- A memory record can never be the root-cause object.

**How it is measured.**
- Each eval run builds its own memory from scratch, so nothing leaks between runs or splits.
- A simulated approver (`eval/oracle_approver.py`) approves correct fixes and turns wrong ones
  into rolled-back negatives.
- Reports count how often memory was shown, how often it was a negative, and how often it was
  cited.
- Memory runs are refused on the test split until the defaults are chosen on dev.

**Production would need:** real ticket history with resolutions, and a decay rule so that fixes
from an old configuration stop being suggested after it changes.

## 2. Blast-radius analysis

**Problem.** A one-row change can touch a whole process chain. A consultant approving a diff
needs to see who else depends on that row.

**What is built.**
- [`data/landscape/deps/dependency_map.json`](../data/landscape/deps/dependency_map.json) lists:
  - eight business processes and the tables each one uses;
  - foreign-key style references between tables.
- `validate_deps` checks every reference against the real rows. A reference must point at a
  key field, so that it names exactly one row.
- With `BLAST_RADIUS=on`, every proposal shows a panel above its diff listing:
  - the processes, the dependent rows, the jobs and interfaces affected;
  - the users and roles affected;
  - the rollback plan.
- Thresholds live in [`config/blast_radius.toml`](../config/blast_radius.toml). For example, a
  role held by more than 20 users counts as high risk.

**Guardrail.** For a high-risk change, the API refuses approval (422) unless the request carries
the typed phrase `APPROVE <ticket>` and a comment. The console keeps Approve disabled until both
are filled in. The audit log records the risk level with the decision.

**Data.** None of the dev tickets' labelled fixes was high risk (37 medium, 18 low). Four
high-risk tickets (`risk_dev`, T-3101..T-3104) were added in `data/gen-phase4/` so the gate has
something to stop. `data/gen` was left unchanged, so the phase 3 comparisons stay valid.

## 3. Outcomes dashboard

**Problem.** A support lead needs to know whether the agent is worth running: approval rate,
rollbacks, time to proposal and to decision.

**What is built.**
- `/dashboard` and `GET /outcomes` are computed only from the append-only audit log:
  - proposals, approvals, rejections, escalations and rollbacks;
  - medians for time to proposal and time to decision;
  - counts by category, source and day.
- `GET /outcomes.csv` exports the same rows.
- "Hours saved" is labelled an **estimate** on the page. It multiplies audit-log counts by the
  assumptions in [`config/outcomes.toml`](../config/outcomes.toml), which the page lists next to
  the result.

**Honesty rule.** `make demo-seed` writes 14 days of history marked `simulated: true`. While any
simulated row exists, the page shows a banner saying how many proposals are simulated.

## 4. Proactive config auditor

**Problem.** Many tickets are configuration drift that someone could have caught before a user
hit it.

**What is built.** `AUDITOR=on` adds `/findings` and `python -m app.auditor` (`make audit`).
Six rule families run over the landscape with no ticket and no model:

| Rule | What it finds |
|---|---|
| QAS drift | transports imported to QAS but not to PRD |
| Conflicting settings | e.g. overlapping number intervals or condition records |
| Segregation of duties | four SoD role pairs |
| Locked job user | locked or expired batch users that own job steps |
| Inactive partner | an inactive partner that still has recent IDocs |
| Number range | ranges near their end |

- Each finding cites the rows it rests on.
- Where a fix exists, it is dry-run checked.
- One click turns a finding into a normal ticket (source `auditor`), which then goes through the
  usual investigation and approval. Nothing is changed from the findings page.

**Measured.** `eval/auditor_eval.py` plants known problems and near-miss decoys in a seeded
copy of the landscape, using a dev seed and a separate test seed:

| Report | Variant | Recall | Precision | Near misses reported |
|---|---|---|---|---|
| [auditor-dev](../eval/reports/20261206T072429Z-4a0d426-auditor-dev.md) | dev | 100% (8/8) | 100% (8/8) | 0 of 10 |

The rules were written by the same person who planted the problems, so this shows the rules do
what they say. It is not a measure of real-world recall. The test-seed variant has not been run.

## 5. Cross-system incidents

**Problem.** A ticket often names the system where the symptom shows up, not the one at fault.
For example, a warehouse putaway fails because a plant is missing in S/4.

**What is built.**
- Two connected systems were added: a planning system (`PLAN_*` tables) and a WMS (`WMS_*`).
- Read-only tools `lookup_planning` and `lookup_wms` are registered only when that data exists.
- Fixes may write to their tables; the run logs are read-only.

**Data.** A separate set in `data/gen-phase4/` has five templates and 24 tickets, split into
`cross_dev` and `cross_test` (12 each). The labels record both `symptom_system` and
`root_system`. Reports add a cross-system table showing which system each fix touched.

**Mock baseline.** The rule-based mock provider knows nothing about PLAN/WMS, so it escalates
these tickets. That gives a floor, not a result.

## 6. Email and Slack intake

**Problem.** Tickets arrive by email and chat, not only through a console.

**What is built.**
- With `INTAKE=on`, three endpoints accept tickets:
  - `POST /intake/email` takes a raw email;
  - `POST /intake/email/poll` reads a folder of `.eml` files, or a Mailpit-style API;
  - `POST /intake/slack/events` takes Slack events and verifies the v0 HMAC signature within a
    300-second window.
- A `[P1]`..`[P4]` in the subject and a `System:` line in the body set the priority and the
  system.
- Each message becomes one ticket, and a repeat (same Message-ID or Slack event ID) does not
  create another.
- The sender gets one reply with a link to the console. Replies go over SMTP when `SMTP_HOST` is
  set; otherwise they are written to an outbox folder.
- Secrets come only from the environment (`SLACK_SIGNING_SECRET`, `SLACK_BOT_TOKEN`).

**Tested** with fake payloads, `httpx.MockTransport` and a fake SMTP class. No real mailbox or
Slack workspace is needed or used.

## What happens next

1. Run each flag on the dev split with qwen2.5:7b and Gemini, one feature at a time, and add the
   reports to `eval/reports/INDEX.md`.
2. Turn on, by default, only the features that help on dev without hurting elsewhere.
3. Run the chosen configuration once on the test splits (`test`, `cross_test`, and the auditor
   test seed).
