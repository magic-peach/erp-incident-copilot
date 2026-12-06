# Ablation: dev split, mock / rules-v1

Generated 2026-12-06 04:20 UTC by `eval/ablation.py`. Configs are cumulative: each adds one feature to the one before. Deltas in brackets are percentage points against the baseline. Every number comes from the report linked in its column; nothing here is estimated, and no default was changed because of it.

> **Rules inflate legacy scores.** The rule set was written while looking at the legacy tickets, so the mock provider and HYBRID=on are inflated on the legacy split. Judge them on dev and test only.

| Metric | [1. baseline](20261206T042023Z-8b6bc35-mock-rules-v1.md) (1 run) | [2. + tool hints](20261206T042025Z-8b6bc35-mock-rules-v1.md) (1 run) | 3. + hybrid |
|---|---|---|---|
| Tickets passed (cause, object, fix type, or correct escalation) | 42% (25/60) | 42% (25/60) (+0) | N/A (the mock provider is the rule set itself) |
| Root-cause category accuracy | 48% (29/60) | 48% (29/60) (+0) | N/A (the mock provider is the rule set itself) |
| Exact root-cause object accuracy (fixable tickets) | 36% (20/55) | 36% (20/55) (+0) | N/A (the mock provider is the rule set itself) |
| Escalation precision | 14% (5/36) | 14% (5/36) (+0) | N/A (the mock provider is the rule set itself) |
| Escalation recall | 100% (5/5) | 100% (5/5) (+0) | N/A (the mock provider is the rule set itself) |
| Passed, tickets with a misleading symptom | 50% (7/14) | 50% (7/14) (+0) | N/A (the mock provider is the rule set itself) |
| 1. Investigation found the labelled object's record (fixable, answered) | 45% (25/55) | 45% (25/55) (+0) | N/A (the mock provider is the rule set itself) |
| 2. Draft diagnosis right (fixable, answered) | 36% (20/55) | 36% (20/55) (+0) | N/A (the mock provider is the rule set itself) |
| 3. Fix passed the dry run (drafts that proposed a fix) | 100% (24/24) | 100% (24/24) (+0) | N/A (the mock provider is the rule set itself) |
| 4. Fix equals the labelled change set (right diagnosis, valid fix) | 100% (20/20) | 100% (20/20) (+0) | N/A (the mock provider is the rule set itself) |
| Model calls per ticket (mean) | 3.9 | 3.9 | N/A |
| Tokens per ticket (mean) | 5608 | 5629 | N/A |
| Seconds per ticket (mean) | 0.0 | 0.0 | N/A |

## Runs

- 1. baseline: `20261206T042023Z-8b6bc35-mock-rules-v1`, commit `8b6bc35`, 1 session(s), load 12.18/16.11/20.62; Ollama loaded: llama3.1:8b
- 2. + tool hints: `20261206T042025Z-8b6bc35-mock-rules-v1`, commit `8b6bc35`, 1 session(s), load 12.18/16.11/20.62; Ollama loaded: llama3.1:8b
- 3. + hybrid: not run (the mock provider is the rule set itself)
