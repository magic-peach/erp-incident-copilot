# Ablation: dev split, direct / qwen2.5_7b

Generated 2026-12-06 17:56 UTC by `eval/ablation.py`. Configs are cumulative: each adds one feature to the one before. Deltas in brackets are percentage points against the baseline. Every number comes from the report linked in its column; nothing here is estimated, and no default was changed because of it.

> **Rules inflate legacy scores.** The rule set was written while looking at the legacy tickets, so the mock provider and HYBRID=on are inflated on the legacy split. Judge them on dev and test only.

| Metric | [1. baseline](20261206T122558Z-682bec5-direct-qwen2.5_7b.md) (1 run) | [2. + tool hints](20261206T142056Z-682bec5-direct-qwen2.5_7b.md) (1 run) | [3. + hybrid](20261206T161137Z-682bec5-direct-qwen2.5_7b.md) (1 run) | 4. + voting (N=3) | 5. + verifier (full) |
|---|---|---|---|---|---|
| Tickets passed (cause, object, fix type, or correct escalation) | 8% (5/60) | 7% (4/60) (-2) | 7% (4/60) (-2) | N/A (replay exited 1 without a report) | N/A (replay exited 1 without a report) |
| Root-cause category accuracy | 37% (22/60) | 33% (20/60) (-3) | 33% (20/60) (-3) | N/A (replay exited 1 without a report) | N/A (replay exited 1 without a report) |
| Exact root-cause object accuracy (fixable tickets) | 15% (8/55) | 13% (7/55) (-2) | 31% (17/55) (+16) | N/A (replay exited 1 without a report) | N/A (replay exited 1 without a report) |
| Escalation precision | 10% (3/31) | 9% (2/22) (-1) | 9% (2/23) (-1) | N/A (replay exited 1 without a report) | N/A (replay exited 1 without a report) |
| Escalation recall | 60% (3/5) | 40% (2/5) (-20) | 40% (2/5) (-20) | N/A (replay exited 1 without a report) | N/A (replay exited 1 without a report) |
| Passed, tickets with a misleading symptom | 0% (0/14) | 0% (0/14) (+0) | 0% (0/14) (+0) | N/A (replay exited 1 without a report) | N/A (replay exited 1 without a report) |
| 1. Investigation found the labelled object's record (fixable, answered) | 33% (17/52) | 32% (17/53) (-1) | 32% (17/53) (-1) | N/A (replay exited 1 without a report) | N/A (replay exited 1 without a report) |
| 2. Draft diagnosis right (fixable, answered) | 4% (2/52) | 4% (2/53) (-0) | 21% (11/53) (+17) | N/A (replay exited 1 without a report) | N/A (replay exited 1 without a report) |
| 3. Fix passed the dry run (drafts that proposed a fix) | 78% (28/36) | 78% (36/46) (+0) | 76% (35/46) (-2) | N/A (replay exited 1 without a report) | N/A (replay exited 1 without a report) |
| 4. Fix equals the labelled change set (right diagnosis, valid fix) | 100% (2/2) | 100% (2/2) (+0) | 100% (2/2) (+0) | N/A (replay exited 1 without a report) | N/A (replay exited 1 without a report) |
| Model calls per ticket (mean) | 5.4 | 5.6 | 5.6 | N/A | N/A |
| Tokens per ticket (mean) | 9591 | 10316 | 10492 | N/A | N/A |
| Seconds per ticket (mean) | 114.0 | 113.9 | 99.3 | N/A | N/A |
| Cost per ticket (USD, mean) | 0.0000 | 0.0000 | 0.0000 | N/A | N/A |

## Runs

- 1. baseline: `20261206T122558Z-682bec5-direct-qwen2.5_7b`, commit `682bec5`, 1 session(s), load 10.9/12.63/14.14; Ollama loaded: qwen2.5:7b
- 2. + tool hints: `20261206T142056Z-682bec5-direct-qwen2.5_7b`, commit `682bec5`, 1 session(s), load 12.19/11.72/14.11; Ollama loaded: qwen2.5:7b
- 3. + hybrid: `20261206T161137Z-682bec5-direct-qwen2.5_7b`, commit `682bec5`, 1 session(s), load 9.39/10.19/11.76; Ollama loaded: qwen2.5:7b
- 4. + voting (N=3): not run (replay exited 1 without a report)
- 5. + verifier (full): not run (replay exited 1 without a report)
