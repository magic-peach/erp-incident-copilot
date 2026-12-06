# Replay report: test split, mock / rules-v1

| | |
|---|---|
| Date (UTC) | 2026-12-05 15:46 |
| Commit | `f16afd5-dirty` |
| Provider / model | mock / rules-v1 |
| Split | test (60 tickets) |
| Mode | full investigation |
| Runs | 1 (seeds 0 to 0) |
| Note | mock baseline (pipeline check, not a model result) |

All data is synthetic. Numbers below come from this run only.

> The mock provider is a hand-written rule set (`backend/app/agent/heuristics.py`), written against the legacy tickets. It never sees labels. Its score shows the pipeline works end to end; it is **not** a measure of a language model.

## Headline

| Metric | Value |
|---|---|
| Tickets passed (cause, object, fix type, or correct escalation) | 43% (26/60) |
| Root-cause category accuracy | 50% (30/60) |
| Exact root-cause object accuracy (fixable tickets) | 38% (21/55) |
| Escalation precision | 14% (5/35) |
| Escalation recall | 100% (5/5) |
| Passed, tickets with a misleading symptom | 30% (3/10) |
| Passed, tickets without a misleading symptom | 46% (23/50) |
| Cited evidence IDs that exist | 100% (56/56) |
| Cited evidence that is relevant (fixable tickets) | 93% (52/56) |
| Tickets lost to provider errors (counted as failures) | 0/60 |

Relevant means the cited record names the labelled table or one of its key values. Every cited ID is looked up again in the landscape, independently of the agent.

## Stages

Where a ticket is lost, in pipeline order. *Draft* is the diagnosis before the confidence threshold and the fix step. Rows that need labels the legacy set doesn't have (key evidence, expected change sets) show n/a there.

| Metric | Value |
|---|---|
| 1. Investigation found the labelled object's record (fixable, answered) | 47% (26/55) |
| 1. Labelled key evidence collected (records) | 44% (78/177) |
| 2. Draft diagnosis right, given the evidence was found | 81% (21/26) |
| 2. Draft diagnosis right (fixable, answered) | 38% (21/55) |
| 3. Fix passed the dry run (drafts that proposed a fix) | 100% (25/25) |
| 3. ... on the first attempt | 100% (25/25) |
| 4. Fix equals the labelled change set (right diagnosis, valid fix) | 100% (21/21) |
| 4. Fix makes the labelled kind of change to the labelled row | 100% (21/21) |
| Valid fixes that matched a landscape suggestion | 88% (22/25) |

Valid fixes by attempt: attempt 1: 25

## Tokens and cost

- Model calls: 234 (3.9 per answered ticket)
- Tokens per ticket: mean 5566 (prompt 5319, completion 247), max 9537 (some counts **estimated** at 4 characters per token)
- Cost per ticket: mean $0.0000, total $0.0000 (`config/pricing.toml`, or the router's own figure)
- Latency per call p50 / p95: 0 ms / 0 ms
- Router failovers: 0; cache hits: 0

| Purpose | Provider | Backend | Model | Calls | Mean prompt tokens |
|---|---|---|---|---|---|
| diagnose | mock | mock | rules-v1 | 60 | 2135 |
| fix | mock | mock | rules-v1 | 25 | 838 |
| plan | mock | mock | rules-v1 | 149 | 1141 |

## Calibration

Expected calibration error of the draft confidence: **0.116** (fixable tickets with a non-escalated draft; correct = right category and object; 10 equal-width bins).

| Confidence | Drafts | Mean confidence | Accuracy |
|---|---|---|---|
| 0.7 to 0.8 | 8 | 0.75 | 100% |
| 0.8 to 0.9 | 17 | 0.82 | 76% |

`eval/threshold.py` sweeps the escalation threshold over dev-split reports.

## Failures

- **unneeded escalation** (30): T-2001, T-2006, T-2012, T-2015, T-2024, T-2027, T-2029, T-2041, T-2044, T-2049, T-2050, T-2051, T-2052, T-2056, T-2057, T-2064, T-2068, T-2075, T-2082, T-2085, T-2090, T-2094, T-2095, T-2102, T-2104, T-2105, T-2107, T-2109, T-2112, T-2113 (misleading symptom: T-2001, T-2029, T-2056, T-2057, T-2090, T-2105, T-2107)
- **wrong object** (4): T-2008, T-2046, T-2055, T-2111

Validation rejections (each was fed back and retried):

None.

Provider errors (kept apart from model mistakes):

None.

## Per ticket

| Ticket | Category | Misleading | Template | Passes | Reasons for failing |
|---|---|---|---|---|---|
| T-2001 | interface | yes | idoc_wrong_process_code | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2003 | master_data |  | md_plant_extension | 1/1 |  |
| T-2006 | master_data |  | md_vendor_central_block | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2007 | auth |  | auth_missing_value | 1/1 |  |
| T-2008 | job |  | job_missing_variant | 0/1 | object USR02/BNAME=BATCH_QM93, expected VARID/REPORT=ZWM_SETTLE_57,VARIANT=MEC_2026 |
| T-2011 | auth |  | auth_missing_value | 1/1 |  |
| T-2012 | interface |  | idoc_wrong_process_code | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2013 | job |  | job_locked_user | 1/1 |  |
| T-2015 | config |  | cfg_number_range_year | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2016 | master_data |  | md_plant_extension | 1/1 |  |
| T-2020 | unknown |  | esc_business_question | 1/1 |  |
| T-2024 | interface |  | idoc_missing_inbound | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2025 | master_data |  | md_plant_extension | 1/1 |  |
| T-2026 | config | yes | cfg_valuation_area | 1/1 |  |
| T-2027 | interface |  | idoc_partner_inactive | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2028 | config |  | cfg_valuation_area | 1/1 |  |
| T-2029 | job | yes | job_expired_user | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2031 | auth |  | auth_missing_value | 1/1 |  |
| T-2034 | auth |  | auth_missing_value | 1/1 |  |
| T-2036 | config |  | cfg_tax_code | 1/1 |  |
| T-2041 | job |  | job_number_range | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2043 | unknown |  | esc_no_trace | 1/1 |  |
| T-2044 | interface |  | idoc_message_type | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2046 | config |  | cfg_account_determination | 0/1 | object T030/BKLAS=3000,BWMOD=0001,KOMOK=VBR,KTOPL=INT,KTOSL=GBB, expected T030/BKLAS=3214,BWMOD=0001,KOMOK=VBR,KTOPL=INT,KTOSL=GBB |
| T-2049 | job |  | job_number_range | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2050 | master_data |  | md_sales_area | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2051 | job |  | job_expired_user | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2052 | config |  | cfg_pricing_validity | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2054 | unknown |  | esc_performance | 1/1 |  |
| T-2055 | config |  | cfg_account_determination | 0/1 | object T030/BKLAS=3000,BWMOD=0001,KOMOK=VBR,KTOPL=INT,KTOSL=GBB, expected T030/BKLAS=3705,BWMOD=0001,KOMOK=VBR,KTOPL=INT,KTOSL=GBB |
| T-2056 | interface | yes | idoc_wrong_process_code | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2057 | interface | yes | idoc_missing_inbound | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2058 | auth |  | auth_missing_value | 1/1 |  |
| T-2061 | unknown |  | esc_performance | 1/1 |  |
| T-2063 | auth |  | auth_missing_value | 1/1 |  |
| T-2064 | config |  | cfg_number_range_year | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2067 | config |  | cfg_tax_code | 1/1 |  |
| T-2068 | master_data |  | md_vendor_payment_block | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2075 | job |  | job_number_range | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2078 | auth | yes | auth_missing_value | 1/1 |  |
| T-2079 | auth |  | auth_missing_value | 1/1 |  |
| T-2082 | job |  | job_expired_user | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2085 | master_data |  | md_sales_area | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2090 | master_data | yes | md_vendor_central_block | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2091 | auth |  | auth_missing_value | 1/1 |  |
| T-2092 | job | yes | job_locked_user | 1/1 |  |
| T-2094 | interface |  | idoc_partner_inactive | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2095 | master_data |  | md_vendor_payment_block | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2096 | unknown |  | esc_other_system | 1/1 |  |
| T-2099 | auth |  | auth_missing_value | 1/1 |  |
| T-2102 | interface |  | idoc_message_type | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2104 | interface |  | idoc_partner_inactive | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2105 | interface | yes | idoc_missing_inbound | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2107 | master_data | yes | md_vendor_payment_block | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2109 | master_data |  | md_vendor_central_block | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2110 | config |  | cfg_valuation_area | 1/1 |  |
| T-2111 | job |  | job_locked_user | 0/1 | object USR02/BNAME=BATCH_SD80, expected USR02/BNAME=BATCH_MM9 |
| T-2112 | job |  | job_missing_variant | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2113 | config |  | cfg_pricing_validity | 0/1 | escalated instead of fixing: None of the logs, dumps, IDocs, authorization checks or config lookups explain the symptom |
| T-2120 | auth |  | auth_missing_value | 1/1 |  |
