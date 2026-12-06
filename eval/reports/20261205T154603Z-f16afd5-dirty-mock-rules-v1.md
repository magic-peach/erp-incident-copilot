# Replay report: dev split, mock / rules-v1

| | |
|---|---|
| Date (UTC) | 2026-12-05 15:46 |
| Commit | `f16afd5-dirty` |
| Provider / model | mock / rules-v1 |
| Split | dev (60 tickets) |
| Mode | oracle evidence (12 decoys) |
| Runs | 1 (seeds 0 to 0) |
| Note | mock, oracle evidence |

All data is synthetic. Numbers below come from this run only.

> **Oracle evidence (eval only).** The investigation step was skipped: the model was handed the labelled records plus unrelated decoy rows. This measures diagnosis and fix on their own; it is not how the product runs.

> The mock provider is a hand-written rule set (`backend/app/agent/heuristics.py`), written against the legacy tickets. It never sees labels. Its score shows the pipeline works end to end; it is **not** a measure of a language model.

## Headline

| Metric | Value |
|---|---|
| Tickets passed (cause, object, fix type, or correct escalation) | 48% (29/60) |
| Root-cause category accuracy | 48% (29/60) |
| Exact root-cause object accuracy (fixable tickets) | 44% (24/55) |
| Escalation precision | 14% (5/36) |
| Escalation recall | 100% (5/5) |
| Passed, tickets with a misleading symptom | 43% (6/14) |
| Passed, tickets without a misleading symptom | 50% (23/46) |
| Cited evidence IDs that exist | 100% (48/48) |
| Cited evidence that is relevant (fixable tickets) | 100% (48/48) |
| Passed, excluding the 5 prompt-example tickets | 47% (26/55) |
| Tickets lost to provider errors (counted as failures) | 0/60 |

Relevant means the cited record names the labelled table or one of its key values. Every cited ID is looked up again in the landscape, independently of the agent.

## Stages

Where a ticket is lost, in pipeline order. *Draft* is the diagnosis before the confidence threshold and the fix step. Rows that need labels the legacy set doesn't have (key evidence, expected change sets) show n/a there.

| Metric | Value |
|---|---|
| 1. Investigation found the labelled object's record (fixable, answered) | 100% (55/55) |
| 1. Labelled key evidence collected (records) | 100% (173/173) |
| 2. Draft diagnosis right, given the evidence was found | 44% (24/55) |
| 2. Draft diagnosis right (fixable, answered) | 44% (24/55) |
| 3. Fix passed the dry run (drafts that proposed a fix) | 100% (24/24) |
| 3. ... on the first attempt | 100% (24/24) |
| 4. Fix equals the labelled change set (right diagnosis, valid fix) | 88% (21/24) |
| 4. Fix makes the labelled kind of change to the labelled row | 100% (24/24) |
| Valid fixes that matched a landscape suggestion | 88% (21/24) |

Valid fixes by attempt: attempt 1: 24

## Tokens and cost

- Model calls: 84 (1.4 per answered ticket)
- Tokens per ticket: mean 3199 (prompt 3050, completion 149), max 4068 (some counts **estimated** at 4 characters per token)
- Cost per ticket: mean $0.0000, total $0.0000 (`config/pricing.toml`, or the router's own figure)
- Latency per call p50 / p95: 0 ms / 0 ms
- Router failovers: 0; cache hits: 0

| Purpose | Provider | Backend | Model | Calls | Mean prompt tokens |
|---|---|---|---|---|---|
| diagnose | mock | mock | rules-v1 | 60 | 2712 |
| fix | mock | mock | rules-v1 | 24 | 847 |

## Calibration

Expected calibration error of the draft confidence: **0.217** (fixable tickets with a non-escalated draft; correct = right category and object; 10 equal-width bins).

| Confidence | Drafts | Mean confidence | Accuracy |
|---|---|---|---|
| 0.6 to 0.7 | 3 | 0.66 | 100% |
| 0.7 to 0.8 | 7 | 0.77 | 100% |
| 0.8 to 0.9 | 14 | 0.82 | 100% |

`eval/threshold.py` sweeps the escalation threshold over dev-split reports.

## Failures

- **unneeded escalation** (31): T-2002, T-2004, T-2009, T-2014, T-2017, T-2019, T-2022, T-2032, T-2035, T-2039, T-2042, T-2047, T-2048, T-2053, T-2059, T-2060, T-2069, T-2073, T-2074, T-2077, T-2081, T-2086, T-2087, T-2088, T-2093, T-2098, T-2100, T-2103, T-2106, T-2115, T-2116 (misleading symptom: T-2014, T-2017, T-2039, T-2047, T-2053, T-2059, T-2060, T-2093)

Validation rejections (each was fed back and retried):

None.

Provider errors (kept apart from model mistakes):

None.

## Per ticket

| Ticket | Category | Misleading | Template | Passes | Reasons for failing |
|---|---|---|---|---|---|
| T-2002 | config |  | cfg_account_determination | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2004 | job |  | job_number_range | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2005 (prompt example) | master_data |  | md_vendor_payment_block | 1/1 |  |
| T-2009 | master_data |  | md_plant_extension | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2010 | master_data |  | md_vendor_payment_block | 1/1 |  |
| T-2014 | interface | yes | idoc_message_type | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2017 | interface | yes | idoc_message_type | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2018 | job | yes | job_locked_user | 1/1 |  |
| T-2019 | master_data |  | md_plant_extension | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2021 | config | yes | cfg_tax_code | 1/1 |  |
| T-2022 | job |  | job_missing_variant | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2023 (prompt example) | auth |  | auth_missing_value | 1/1 |  |
| T-2030 | auth | yes | auth_missing_value | 1/1 |  |
| T-2032 | master_data |  | md_vendor_central_block | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2033 | unknown |  | esc_business_question | 1/1 |  |
| T-2035 | config |  | cfg_account_determination | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2037 | job | yes | job_locked_user | 1/1 |  |
| T-2038 | unknown |  | esc_performance | 1/1 |  |
| T-2039 | job | yes | job_number_range | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2040 | auth | yes | auth_missing_value | 1/1 |  |
| T-2042 (prompt example) | interface |  | idoc_partner_inactive | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2045 | job |  | job_locked_user | 1/1 |  |
| T-2047 | job | yes | job_missing_variant | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2048 | interface |  | idoc_missing_inbound | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2053 | interface | yes | idoc_missing_inbound | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2059 | master_data | yes | md_plant_extension | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2060 | interface | yes | idoc_wrong_process_code | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2062 | unknown |  | esc_no_trace | 1/1 |  |
| T-2065 (prompt example) | config |  | cfg_number_range_year | 1/1 |  |
| T-2066 | auth |  | auth_missing_value | 1/1 |  |
| T-2069 | master_data |  | md_sales_area | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2070 | config |  | cfg_valuation_area | 1/1 |  |
| T-2071 | auth |  | auth_missing_value | 1/1 |  |
| T-2072 | unknown |  | esc_other_system | 1/1 |  |
| T-2073 | interface |  | idoc_missing_inbound | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2074 | job |  | job_missing_variant | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2076 | config |  | cfg_valuation_area | 1/1 |  |
| T-2077 (prompt example) | job |  | job_expired_user | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2080 | auth |  | auth_missing_value | 1/1 |  |
| T-2081 | job |  | job_expired_user | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2083 | config |  | cfg_number_range_year | 1/1 |  |
| T-2084 | auth |  | auth_missing_value | 1/1 |  |
| T-2086 | interface |  | idoc_wrong_process_code | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2087 | master_data |  | md_sales_area | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2088 | interface |  | idoc_partner_inactive | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2089 | master_data |  | md_vendor_payment_block | 1/1 |  |
| T-2093 | interface | yes | idoc_partner_inactive | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2097 | auth |  | auth_missing_value | 1/1 |  |
| T-2098 | job |  | job_expired_user | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2100 | interface |  | idoc_message_type | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2101 | auth |  | auth_missing_value | 1/1 |  |
| T-2103 | master_data |  | md_vendor_central_block | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2106 | config |  | cfg_pricing_validity | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2108 | config |  | cfg_tax_code | 1/1 |  |
| T-2114 | config |  | cfg_number_range_year | 1/1 |  |
| T-2115 | master_data |  | md_sales_area | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2116 | config |  | cfg_pricing_validity | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2117 | auth |  | auth_missing_value | 1/1 |  |
| T-2118 | unknown |  | esc_other_system | 1/1 |  |
| T-2119 | auth | yes | auth_missing_value | 1/1 |  |
