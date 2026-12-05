# Replay evaluation report: Groq (partial record)

Provider: **router** → Groq `openai/gpt-oss-120b`, failing over to `qwen/qwen3.8-27b`
([config/router.groq.toml](../config/router.groq.toml)). 1 run, 25 tickets, 2026-12-05, code at
commit `0dec494` plus the Groq config. All data is synthetic.

> **How this file was made.** The full report from this run was overwritten by a second run that
> was cut short by Groq's free-tier daily token limit (200,000 tokens/day for gpt-oss-120b). What
> survives is the headline table, copied from the original report before the rerun, and the
> per-ticket lines the run printed. Nothing here is estimated.

**8 of 25 tickets never got a model answer** (provider errors: Groq rate limits, and gpt-oss
calling a native tool the request did not declare, which Groq rejects with HTTP 400). They are
counted as failures below. On the 17 tickets that got an answer, 6 passed. Both escalation
tickets were among the 8, so the escalation numbers say nothing about the model.

## Headline

| Metric | Value |
|---|---|
| Tickets passed (cause, object, fix type, or correct escalation) | 24% (6/25) |
| Root-cause category accuracy | 24% (6/25) |
| Exact root-cause object accuracy (fixable tickets) | 30% (7/23) |
| Escalation precision | 0% (0/10) |
| Escalation recall | 0% (0/2) |
| Cited evidence IDs that exist | 100% (20/20) |
| Cited evidence that is relevant (fixable tickets) | 90% (18/20) |
| Mean tool calls per ticket | 3.2 |

## Per ticket (console output of the run)

```
run 1 T-1001 FAIL escalated instead of fixing: Validation failed twice:
run 1 T-1002 PASS correct cause, object and fix type
run 1 T-1003 FAIL escalated instead of fixing: Validation failed twice:
run 1 T-1004 FAIL category config, expected job (USR02/BNAME=BATCH_MM)
run 1 T-1101 FAIL provider error: router error: all candidate backends failed (6 attempts): groq-qwen3.8-27b#1: transient: H
run 1 T-1102 FAIL escalated instead of fixing: Validation failed twice:
run 1 T-1103 FAIL escalated instead of fixing: Validation failed twice:
run 1 T-1104 FAIL escalated instead of fixing: Validation failed twice:
run 1 T-1105 FAIL escalated instead of fixing: Validation failed twice:
run 1 T-1201 PASS correct cause, object and fix type
run 1 T-1202 PASS correct cause, object and fix type
run 1 T-1203 PASS correct cause, object and fix type
run 1 T-1204 PASS correct cause, object and fix type
run 1 T-1205 PASS correct cause, object and fix type
run 1 T-1301 FAIL escalated instead of fixing: I inspected the snapshot for any signs of inbound IDoc processing for customer 200017: che
run 1 T-1302 FAIL escalated instead of fixing: Validation failed twice:
run 1 T-1303 FAIL escalated instead of fixing: Validation failed twice:
run 1 T-1304 FAIL escalated instead of fixing: Validation failed twice:
run 1 T-1305 FAIL provider error: router error: all candidate backends failed (6 attempts): groq-qwen3.8-27b#1: transient: H
run 1 T-1401 FAIL provider error: router error: all candidate backends failed (3 attempts): groq-gpt-oss-120b#1: permanent: 
run 1 T-1402 FAIL provider error: router error: no backend satisfies the request: groq-gpt-oss-120b: circuit open; groq-qwen
run 1 T-1403 FAIL provider error: router error: no backend satisfies the request: groq-gpt-oss-120b: circuit open; groq-qwen
run 1 T-1404 FAIL provider error: router error: no backend satisfies the request: groq-gpt-oss-120b: circuit open; groq-qwen
run 1 T-1501 FAIL provider error: router error: no backend satisfies the request: groq-gpt-oss-120b: circuit open; groq-qwen
run 1 T-1502 FAIL provider error: router error: no backend satisfies the request: groq-gpt-oss-120b: circuit open; groq-qwen
```

## What changed afterwards

The planner prompt now says the tools are not available as function calls. In the cut-short
rerun, Groq returned no `tool_use_failed` errors (there were 11 before the change), but the
daily token limit was reached after 8 tickets, so there is no complete run with that change yet.
