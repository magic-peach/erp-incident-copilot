# Replay report: dev split, direct / openai_gpt-oss-120b

| | |
|---|---|
| Date (UTC) | 2026-12-05 16:08 |
| Commit | `82b7f8a` |
| Provider / model | direct / openai_gpt-oss-120b |
| Split | dev (18 tickets) |
| Mode | oracle evidence (12 decoys) |
| Runs | 1 (seeds 0 to 0) |
| Note | Groq free tier, 18-ticket stratified dev subset, oracle evidence (not the full run) |

All data is synthetic. Numbers below come from this run only.

> **Oracle evidence (eval only).** The investigation step was skipped: the model was handed the labelled records plus unrelated decoy rows. This measures diagnosis and fix on their own; it is not how the product runs.

## Headline

| Metric | Value |
|---|---|
| Tickets passed (cause, object, fix type, or correct escalation) | 33% (6/18) |
| Root-cause category accuracy | 33% (6/18) |
| Exact root-cause object accuracy (fixable tickets) | 20% (3/15) |
| Escalation precision | 100% (3/3) |
| Escalation recall | 100% (3/3) |
| Passed, tickets with a misleading symptom | 33% (2/6) |
| Passed, tickets without a misleading symptom | 33% (4/12) |
| Cited evidence IDs that exist | 100% (11/11) |
| Cited evidence that is relevant (fixable tickets) | 100% (10/10) |
| Tickets lost to provider errors (counted as failures) | 12/18 |

Relevant means the cited record names the labelled table or one of its key values. Every cited ID is looked up again in the landscape, independently of the agent.

## Stages

Where a ticket is lost, in pipeline order. *Draft* is the diagnosis before the confidence threshold and the fix step. Rows that need labels the legacy set doesn't have (key evidence, expected change sets) show n/a there.

| Metric | Value |
|---|---|
| 1. Investigation found the labelled object's record (fixable, answered) | 100% (3/3) |
| 1. Labelled key evidence collected (records) | 100% (10/10) |
| 2. Draft diagnosis right, given the evidence was found | 100% (3/3) |
| 2. Draft diagnosis right (fixable, answered) | 100% (3/3) |
| 3. Fix passed the dry run (drafts that proposed a fix) | 100% (3/3) |
| 3. ... on the first attempt | 100% (3/3) |
| 4. Fix equals the labelled change set (right diagnosis, valid fix) | 100% (3/3) |
| 4. Fix makes the labelled kind of change to the labelled row | 100% (3/3) |
| Valid fixes that matched a landscape suggestion | 100% (3/3) |

Valid fixes by attempt: attempt 1: 3

## Tokens and cost

- Model calls: 9 (1.5 per answered ticket)
- Tokens per ticket: mean 5614 (prompt 4698, completion 916), max 7968
- Cost per ticket: mean $0.0013, total $0.0075 (`config/pricing.toml`, or the router's own figure)
- Latency per call p50 / p95: 28088 ms / 603534 ms
- Router failovers: 0; cache hits: 0

| Purpose | Provider | Backend | Model | Calls | Mean prompt tokens |
|---|---|---|---|---|---|
| diagnose | direct | openai_compatible | openai/gpt-oss-120b | 6 | 3876 |
| fix | direct | openai_compatible | openai/gpt-oss-120b | 3 | 1645 |

## Calibration

Expected calibration error of the draft confidence: **0.050** (fixable tickets with a non-escalated draft; correct = right category and object; 10 equal-width bins).

| Confidence | Drafts | Mean confidence | Accuracy |
|---|---|---|---|
| 0.9 to 1.0 | 3 | 0.95 | 100% |

`eval/threshold.py` sweeps the escalation threshold over dev-split reports.

## Failures

- **provider error** (12): T-2002, T-2004, T-2009, T-2010, T-2014, T-2017, T-2019, T-2021, T-2022, T-2030, T-2048, T-2066 (misleading symptom: T-2014, T-2017, T-2021, T-2030)

Validation rejections (each was fed back and retried):

None.

Provider errors (kept apart from model mistakes):

- rate limited (429): 10
- other: 2

## Per ticket

| Ticket | Category | Misleading | Template | Passes | Reasons for failing |
|---|---|---|---|---|---|
| T-2002 | config |  | cfg_account_determination | 0/1 | provider error: openai_compatible call failed: Client error '429 Too Many Requests' for url 'https://api.g |
| T-2004 | job |  | job_number_range | 0/1 | provider error: openai_compatible call failed: Client error '429 Too Many Requests' for url 'https://api.g |
| T-2009 | master_data |  | md_plant_extension | 0/1 | provider error: openai_compatible call failed: Client error '429 Too Many Requests' for url 'https://api.g |
| T-2010 | master_data |  | md_vendor_payment_block | 0/1 | provider error: openai_compatible call failed: Client error '429 Too Many Requests' for url 'https://api.g |
| T-2014 | interface | yes | idoc_message_type | 0/1 | provider error: openai_compatible call failed: Client error '429 Too Many Requests' for url 'https://api.g |
| T-2017 | interface | yes | idoc_message_type | 0/1 | provider error: openai_compatible call failed: Client error '429 Too Many Requests' for url 'https://api.g |
| T-2018 | job | yes | job_locked_user | 1/1 |  |
| T-2019 | master_data |  | md_plant_extension | 0/1 | provider error: openai_compatible call failed: Client error '429 Too Many Requests' for url 'https://api.g |
| T-2021 | config | yes | cfg_tax_code | 0/1 | provider error: openai_compatible call failed: Client error '429 Too Many Requests' for url 'https://api.g |
| T-2022 | job |  | job_missing_variant | 0/1 | provider error: openai_compatible call failed: Client error '429 Too Many Requests' for url 'https://api.g |
| T-2030 | auth | yes | auth_missing_value | 0/1 | provider error: openai_compatible call failed: Client error '429 Too Many Requests' for url 'https://api.g |
| T-2033 | unknown |  | esc_business_question | 1/1 |  |
| T-2035 | config |  | cfg_account_determination | 1/1 |  |
| T-2038 | unknown |  | esc_performance | 1/1 |  |
| T-2040 | auth | yes | auth_missing_value | 1/1 |  |
| T-2048 | interface |  | idoc_missing_inbound | 0/1 | provider error: openai_compatible call failed:  |
| T-2062 | unknown |  | esc_no_trace | 1/1 |  |
| T-2066 | auth |  | auth_missing_value | 0/1 | provider error: openai_compatible call failed:  |
