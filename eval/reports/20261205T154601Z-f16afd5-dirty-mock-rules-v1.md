# Replay report: dev split, mock / rules-v1

| | |
|---|---|
| Date (UTC) | 2026-12-05 15:46 |
| Commit | `f16afd5-dirty` |
| Provider / model | mock / rules-v1 |
| Split | dev (60 tickets) |
| Mode | full investigation |
| Runs | 3 (seeds 0 to 2) |
| Note | mock baseline |

All data is synthetic. Numbers below come from this run only.

> The mock provider is a hand-written rule set (`backend/app/agent/heuristics.py`), written against the legacy tickets. It never sees labels. Its score shows the pipeline works end to end; it is **not** a measure of a language model.

## Headline

Mean over runs, with the min and max of the per-run rates and each run's counts.

| Metric | Value |
|---|---|
| Tickets passed (cause, object, fix type, or correct escalation) | 42% (min 42%, max 42%; 25/60, 25/60, 25/60) |
| Root-cause category accuracy | 48% (min 48%, max 48%; 29/60, 29/60, 29/60) |
| Exact root-cause object accuracy (fixable tickets) | 36% (min 36%, max 36%; 20/55, 20/55, 20/55) |
| Escalation precision | 14% (min 14%, max 14%; 5/36, 5/36, 5/36) |
| Escalation recall | 100% (min 100%, max 100%; 5/5, 5/5, 5/5) |
| Passed, tickets with a misleading symptom | 50% (min 50%, max 50%; 7/14, 7/14, 7/14) |
| Passed, tickets without a misleading symptom | 39% (min 39%, max 39%; 18/46, 18/46, 18/46) |
| Cited evidence IDs that exist | 100% (min 100%, max 100%; 54/54, 54/54, 54/54) |
| Cited evidence that is relevant (fixable tickets) | 96% (min 96%, max 96%; 52/54, 52/54, 52/54) |
| Passed, excluding the 5 prompt-example tickets | 44% (min 44%, max 44%; 24/55, 24/55, 24/55) |
| Tickets lost to provider errors (counted as failures) | 0/180 |

Relevant means the cited record names the labelled table or one of its key values. Every cited ID is looked up again in the landscape, independently of the agent.

## Stages

Where a ticket is lost, in pipeline order. *Draft* is the diagnosis before the confidence threshold and the fix step. Rows that need labels the legacy set doesn't have (key evidence, expected change sets) show n/a there.

| Metric | Value |
|---|---|
| 1. Investigation found the labelled object's record (fixable, answered) | 45% (min 45%, max 45%; 25/55, 25/55, 25/55) |
| 1. Labelled key evidence collected (records) | 42% (min 42%, max 42%; 73/173, 73/173, 73/173) |
| 2. Draft diagnosis right, given the evidence was found | 80% (min 80%, max 80%; 20/25, 20/25, 20/25) |
| 2. Draft diagnosis right (fixable, answered) | 36% (min 36%, max 36%; 20/55, 20/55, 20/55) |
| 3. Fix passed the dry run (drafts that proposed a fix) | 100% (min 100%, max 100%; 24/24, 24/24, 24/24) |
| 3. ... on the first attempt | 100% (min 100%, max 100%; 24/24, 24/24, 24/24) |
| 4. Fix equals the labelled change set (right diagnosis, valid fix) | 100% (min 100%, max 100%; 20/20, 20/20, 20/20) |
| 4. Fix makes the labelled kind of change to the labelled row | 100% (min 100%, max 100%; 20/20, 20/20, 20/20) |
| Valid fixes that matched a landscape suggestion | 92% (min 92%, max 92%; 22/24, 22/24, 22/24) |

Valid fixes by attempt: attempt 1: 72

## Tokens and cost

- Model calls: 705 (3.9 per answered ticket)
- Tokens per ticket: mean 5653 (prompt 5407, completion 246), max 11611 (some counts **estimated** at 4 characters per token)
- Cost per ticket: mean $0.0000, total $0.0000 (`config/pricing.toml`, or the router's own figure)
- Latency per call p50 / p95: 0 ms / 0 ms
- Router failovers: 0; cache hits: 0

| Purpose | Provider | Backend | Model | Calls | Mean prompt tokens |
|---|---|---|---|---|---|
| diagnose | mock | mock | rules-v1 | 180 | 2156 |
| fix | mock | mock | rules-v1 | 72 | 856 |
| plan | mock | mock | rules-v1 | 453 | 1156 |

## Calibration

Expected calibration error of the draft confidence: **0.114** (fixable tickets with a non-escalated draft; correct = right category and object; 10 equal-width bins).

| Confidence | Drafts | Mean confidence | Accuracy |
|---|---|---|---|
| 0.7 to 0.8 | 21 | 0.75 | 100% |
| 0.8 to 0.9 | 51 | 0.82 | 76% |

`eval/threshold.py` sweeps the escalation threshold over dev-split reports.

## Failures

- **unneeded escalation** (93): T-2004, T-2005, T-2010, T-2014, T-2017, T-2032, T-2039, T-2042, T-2047, T-2048, T-2053, T-2060, T-2065, T-2069, T-2073, T-2074, T-2077, T-2081, T-2083, T-2086, T-2087, T-2088, T-2089, T-2093, T-2098, T-2100, T-2103, T-2106, T-2114, T-2115, T-2116 (misleading symptom: T-2014, T-2017, T-2039, T-2047, T-2053, T-2060, T-2093)
- **wrong object** (12): T-2002, T-2022, T-2035, T-2045

Validation rejections (each was fed back and retried):

None.

Provider errors (kept apart from model mistakes):

None.

## Per ticket

Tickets whose result changed between runs (0): none

| Ticket | Category | Misleading | Template | Passes | Reasons for failing |
|---|---|---|---|---|---|
| T-2002 | config |  | cfg_account_determination | 0/3 | object T030/BKLAS=3000,BWMOD=0001,KOMOK=VBR,KTOPL=INT,KTOSL=GBB, expected T030/BKLAS=3605,BWMOD=0001,KOMOK=VBR,KTOPL=INT,KTOSL=GBB |
| T-2004 | job |  | job_number_range | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2005 (prompt example) | master_data |  | md_vendor_payment_block | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2009 | master_data |  | md_plant_extension | 3/3 |  |
| T-2010 | master_data |  | md_vendor_payment_block | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2014 | interface | yes | idoc_message_type | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2017 | interface | yes | idoc_message_type | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2018 | job | yes | job_locked_user | 3/3 |  |
| T-2019 | master_data |  | md_plant_extension | 3/3 |  |
| T-2021 | config | yes | cfg_tax_code | 3/3 |  |
| T-2022 | job |  | job_missing_variant | 0/3 | object VARID/REPORT=ZFI_PERIOD_CLOSE,VARIANT=MEC_2026, expected VARID/REPORT=ZCO_CLOSE_84,VARIANT=RUN_2026 |
| T-2023 (prompt example) | auth |  | auth_missing_value | 3/3 |  |
| T-2030 | auth | yes | auth_missing_value | 3/3 |  |
| T-2032 | master_data |  | md_vendor_central_block | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2033 | unknown |  | esc_business_question | 3/3 |  |
| T-2035 | config |  | cfg_account_determination | 0/3 | object T030/BKLAS=3000,BWMOD=0001,KOMOK=VBR,KTOPL=INT,KTOSL=GBB, expected T030/BKLAS=3909,BWMOD=0001,KOMOK=VBR,KTOPL=INT,KTOSL=GBB |
| T-2037 | job | yes | job_locked_user | 3/3 |  |
| T-2038 | unknown |  | esc_performance | 3/3 |  |
| T-2039 | job | yes | job_number_range | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2040 | auth | yes | auth_missing_value | 3/3 |  |
| T-2042 (prompt example) | interface |  | idoc_partner_inactive | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2045 | job |  | job_locked_user | 0/3 | object USR02/BNAME=BATCH_PP79, expected USR02/BNAME=BATCH_FI42 |
| T-2047 | job | yes | job_missing_variant | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2048 | interface |  | idoc_missing_inbound | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2053 | interface | yes | idoc_missing_inbound | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2059 | master_data | yes | md_plant_extension | 3/3 |  |
| T-2060 | interface | yes | idoc_wrong_process_code | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2062 | unknown |  | esc_no_trace | 3/3 |  |
| T-2065 (prompt example) | config |  | cfg_number_range_year | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2066 | auth |  | auth_missing_value | 3/3 |  |
| T-2069 | master_data |  | md_sales_area | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2070 | config |  | cfg_valuation_area | 3/3 |  |
| T-2071 | auth |  | auth_missing_value | 3/3 |  |
| T-2072 | unknown |  | esc_other_system | 3/3 |  |
| T-2073 | interface |  | idoc_missing_inbound | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2074 | job |  | job_missing_variant | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2076 | config |  | cfg_valuation_area | 3/3 |  |
| T-2077 (prompt example) | job |  | job_expired_user | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2080 | auth |  | auth_missing_value | 3/3 |  |
| T-2081 | job |  | job_expired_user | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2083 | config |  | cfg_number_range_year | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2084 | auth |  | auth_missing_value | 3/3 |  |
| T-2086 | interface |  | idoc_wrong_process_code | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2087 | master_data |  | md_sales_area | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2088 | interface |  | idoc_partner_inactive | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2089 | master_data |  | md_vendor_payment_block | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2093 | interface | yes | idoc_partner_inactive | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2097 | auth |  | auth_missing_value | 3/3 |  |
| T-2098 | job |  | job_expired_user | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2100 | interface |  | idoc_message_type | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2101 | auth |  | auth_missing_value | 3/3 |  |
| T-2103 | master_data |  | md_vendor_central_block | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2106 | config |  | cfg_pricing_validity | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2108 | config |  | cfg_tax_code | 3/3 |  |
| T-2114 | config |  | cfg_number_range_year | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2115 | master_data |  | md_sales_area | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2116 | config |  | cfg_pricing_validity | 0/3 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2117 | auth |  | auth_missing_value | 3/3 |  |
| T-2118 | unknown |  | esc_other_system | 3/3 |  |
| T-2119 | auth | yes | auth_missing_value | 3/3 |  |
