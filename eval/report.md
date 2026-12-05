# Replay evaluation report

Generated 2026-12-05 15:08 UTC by `eval/replay.py` at commit `9ed31da`. Provider: **mock**, runs: **1**, tickets per run: **25**. All data is synthetic.

> The mock provider is a hand-written rule set (`backend/app/agent/heuristics.py`) by the same author as the dataset. It sees only the ticket and tool results, never the ground truth, but its score shows that the pipeline works end to end. It is **not** a measure of how well a language model does.

## Headline

| Metric | Value |
|---|---|
| Tickets passed (cause, object, fix type, or correct escalation) | 96% (24/25) |
| Root-cause category accuracy | 96% (24/25) |
| Exact root-cause object accuracy (fixable tickets) | 96% (22/23) |
| Escalation precision | 100% (2/2) |
| Escalation recall | 100% (2/2) |
| Cited evidence IDs that exist | 100% (51/51) |
| Cited evidence that is relevant (fixable tickets) | 94% (48/51) |
| Mean tool calls per ticket | 3.7 |
| Tickets lost to provider errors (counted as failures) | 0/25 |

Relevant means the cited record names the ground-truth table or one of its key values. Citation existence is checked by looking every ID up again in the landscape, independently of the agent.

## Confidence vs. accuracy

| Confidence | Tickets | Passed | Accuracy |
|---|---|---|---|
| 0.0 to 0.4 | 2 | 2 | 100% (2/2) |
| 0.4 to 0.6 | 0 | 0 | n/a |
| 0.6 to 0.8 | 13 | 12 | 92% (12/13) |
| 0.8 to 1.0 | 10 | 10 | 100% (10/10) |

Tickets below 0.6 are always escalated, so a pass there means a correct escalation.

## Per ticket

| Ticket | Category (expected) | Misleading symptom | Result | Reason |
|---|---|---|---|---|
| T-1001 | job |  | pass | correct cause, object and fix type |
| T-1002 | job |  | pass | correct cause, object and fix type |
| T-1003 | job |  | pass | correct cause, object and fix type |
| T-1004 | job | yes | pass | correct cause, object and fix type |
| T-1101 | config |  | pass | correct cause, object and fix type |
| T-1102 | config |  | pass | correct cause, object and fix type |
| T-1103 | config |  | pass | correct cause, object and fix type |
| T-1104 | config |  | pass | correct cause, object and fix type |
| T-1105 | config | yes | pass | correct cause, object and fix type |
| T-1201 | auth |  | pass | correct cause, object and fix type |
| T-1202 | auth |  | pass | correct cause, object and fix type |
| T-1203 | auth | yes | pass | correct cause, object and fix type |
| T-1204 | auth |  | fail | category config, expected auth (T001K/BWKEY=1100) |
| T-1205 | auth |  | pass | correct cause, object and fix type |
| T-1301 | interface |  | pass | correct cause, object and fix type |
| T-1302 | interface |  | pass | correct cause, object and fix type |
| T-1303 | interface | yes | pass | correct cause, object and fix type |
| T-1304 | interface |  | pass | correct cause, object and fix type |
| T-1305 | interface |  | pass | correct cause, object and fix type |
| T-1401 | master_data |  | pass | correct cause, object and fix type |
| T-1402 | master_data | yes | pass | correct cause, object and fix type |
| T-1403 | master_data |  | pass | correct cause, object and fix type |
| T-1404 | master_data |  | pass | correct cause, object and fix type |
| T-1501 | unknown |  | pass | escalated as expected |
| T-1502 | unknown |  | pass | escalated as expected |

## Where it fails

- **wrong category** (1): T-1204

## Model calls

- Calls: 96 (3.8 per investigated ticket)
- Latency p50 / p95: 0 ms / 0 ms
- Failovers (router): 0
- Cache hits (router): 0

| Provider | Backend | Model | Calls |
|---|---|---|---|
| mock | mock | rules-v1 | 96 |

Diagnoses rejected by validation (then retried): 0
