# Replay evaluation report

Generated 2026-12-05 12:16 UTC by `eval/replay.py` at commit `23fee33`. Provider: **router**, runs: **1**, tickets per run: **25**. All data is synthetic.

## Headline

| Metric | Value |
|---|---|
| Tickets passed (cause, object, fix type, or correct escalation) | 12% (3/25) |
| Root-cause category accuracy | 12% (3/25) |
| Exact root-cause object accuracy (fixable tickets) | 9% (2/23) |
| Escalation precision | 5% (1/21) |
| Escalation recall | 50% (1/2) |
| Cited evidence IDs that exist | 100% (8/8) |
| Cited evidence that is relevant (fixable tickets) | 83% (5/6) |
| Mean tool calls per ticket | 7.2 |

Relevant means the cited record names the ground-truth table or one of its key values. Citation existence is checked by looking every ID up again in the landscape, independently of the agent.

## Confidence vs. accuracy

| Confidence | Tickets | Passed | Accuracy |
|---|---|---|---|
| 0.0 to 0.4 | 21 | 1 | 5% (1/21) |
| 0.4 to 0.6 | 0 | 0 | n/a |
| 0.6 to 0.8 | 0 | 0 | n/a |
| 0.8 to 1.0 | 4 | 2 | 50% (2/4) |

Tickets below 0.6 are always escalated, so a pass there means a correct escalation.

## Per ticket

| Ticket | Category (expected) | Misleading symptom | Result | Reason |
|---|---|---|---|---|
| T-1001 | job |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1002 | job |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1003 | job |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1004 | job | yes | fail | escalated instead of fixing: Validation failed twice: |
| T-1101 | config |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1102 | config |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1103 | config |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1104 | config |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1105 | config | yes | fail | escalated instead of fixing: Validation failed twice: |
| T-1201 | auth |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1202 | auth |  | pass | correct cause, object and fix type |
| T-1203 | auth | yes | fail | escalated instead of fixing: Validation failed twice: |
| T-1204 | auth |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1205 | auth |  | pass | correct cause, object and fix type |
| T-1301 | interface |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1302 | interface |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1303 | interface | yes | fail | escalated instead of fixing: Validation failed twice: |
| T-1304 | interface |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1305 | interface |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1401 | master_data |  | fail | category auth, expected master_data (AGR_1251/AGR_NAME=Z_PP_PLANNER,FIELD=WERKS,OBJECT=M_MTDI_ORG) |
| T-1402 | master_data | yes | fail | escalated instead of fixing: Validation failed twice: |
| T-1403 | master_data |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1404 | master_data |  | fail | escalated instead of fixing: Validation failed twice: |
| T-1501 | unknown |  | fail | proposed a fix (AGR_1251/AGR_NAME=Z_FI_GL_ACCOUNTANT,FIELD=BUKRS,OBJECT=F_BKPF_BUK) instead of escalating |
| T-1502 | unknown |  | pass | escalated as expected |

## Where it fails

- **unneeded escalation** (20): T-1001, T-1002, T-1003, T-1004, T-1101, T-1102, T-1103, T-1104, T-1105, T-1201, T-1203, T-1204, T-1301, T-1302, T-1303, T-1304, T-1305, T-1402, T-1403, T-1404 (misleading symptom: T-1004, T-1105, T-1203, T-1303, T-1402)
- **wrong category** (1): T-1401
- **missed escalation** (1): T-1501

## Model calls

- Calls: 142 (5.7 per ticket)
- Latency p50 / p95: 9561 ms / 23553 ms
- Failovers (router): 0
- Cache hits (router): 0

| Provider | Backend | Model | Calls |
|---|---|---|---|
| router | ollama-llama3.1-8b | llama3.1:8b | 142 |

Diagnoses rejected by validation (then retried): 96
