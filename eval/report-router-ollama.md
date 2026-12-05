# Replay evaluation report

Generated 2026-12-05 14:26 UTC by `eval/replay.py` at commit `7de2595`. Provider: **router**, runs: **1**, tickets per run: **25**. All data is synthetic.

## Headline

| Metric | Value |
|---|---|
| Tickets passed (cause, object, fix type, or correct escalation) | 12% (3/25) |
| Root-cause category accuracy | 12% (3/25) |
| Exact root-cause object accuracy (fixable tickets) | 4% (1/23) |
| Escalation precision | 9% (2/23) |
| Escalation recall | 100% (2/2) |
| Cited evidence IDs that exist | 100% (5/5) |
| Cited evidence that is relevant (fixable tickets) | 80% (4/5) |
| Mean tool calls per ticket | 5.4 |

Relevant means the cited record names the ground-truth table or one of its key values. Citation existence is checked by looking every ID up again in the landscape, independently of the agent.

## Confidence vs. accuracy

| Confidence | Tickets | Passed | Accuracy |
|---|---|---|---|
| 0.0 to 0.4 | 23 | 2 | 9% (2/23) |
| 0.4 to 0.6 | 0 | 0 | n/a |
| 0.6 to 0.8 | 0 | 0 | n/a |
| 0.8 to 1.0 | 2 | 1 | 50% (1/2) |

Tickets below 0.6 are always escalated, so a pass there means a correct escalation.

## Per ticket

| Ticket | Category (expected) | Misleading symptom | Result | Reason |
|---|---|---|---|---|
| T-1001 | job |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1002 | job |  | fail | category auth, expected job (AGR_1251/AGR_NAME=Z_SD_BILLING,FIELD=FKART,OBJECT=V_VBRK_FKA) |
| T-1003 | job |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1004 | job | yes | fail | escalated instead of fixing: Validation failed twice: |
| T-1101 | config |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1102 | config |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1103 | config |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1104 | config |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1105 | config | yes | fail | escalated instead of fixing: Validation failed twice: |
| T-1201 | auth |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1202 | auth |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1203 | auth | yes | fail | escalated instead of fixing: Validation failed twice: |
| T-1204 | auth |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1205 | auth |  | pass | correct cause, object and fix type |
| T-1301 | interface |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1302 | interface |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1303 | interface | yes | fail | escalated instead of fixing: Validation failed twice: |
| T-1304 | interface |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1305 | interface |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1401 | master_data |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1402 | master_data | yes | fail | escalated instead of fixing: Validation failed twice: |
| T-1403 | master_data |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1404 | master_data |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1501 | unknown |  | pass | escalated as expected |
| T-1502 | unknown |  | pass | escalated as expected |

## Where it fails

- **unneeded escalation** (21): T-1001, T-1003, T-1004, T-1101, T-1102, T-1103, T-1104, T-1105, T-1201, T-1202, T-1203, T-1204, T-1301, T-1302, T-1303, T-1304, T-1305, T-1401, T-1402, T-1403, T-1404 (misleading symptom: T-1004, T-1105, T-1203, T-1303, T-1402)
- **wrong category** (1): T-1002

## Model calls

- Calls: 134 (5.4 per investigated ticket)
- Latency p50 / p95: 8917 ms / 20540 ms
- Failovers (router): 0
- Cache hits (router): 0

| Provider | Backend | Model | Calls |
|---|---|---|---|
| router | ollama-llama3.1-8b | llama3.1:8b | 134 |

Diagnoses rejected by validation (then retried): 77
