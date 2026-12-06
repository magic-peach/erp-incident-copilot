# Router follow-ups

Changes the copilot would like from
[mcp-inference-router](https://github.com/magic-peach/mcp-inference-router). None of them
is made here: this repo doesn't change the router. Line numbers refer to router commit
`4436ddf`.

Until they land, runs that need these features use the copilot's own direct providers
(`LLM_PROVIDER=direct` with `DIRECT_API=ollama`, or `LLM_PROVIDER=gemini`), which already
support them. The router path keeps working, without them.

## 1. Pass temperature through

**Now.** `RouteCompletionParams` (`src/server.rs:15`) has `prompt`, `task_type`,
`max_cost`, `max_latency_ms` and `max_tokens`. `CompletionRequest`
(`src/backend/mod.rs:16`) has `prompt`, `max_tokens` and `timeout`. No backend sends a
temperature, so the Ollama backend (`src/backend/ollama.rs:63`, which sends
`"options": {"num_predict": req.max_tokens}`) uses Ollama's default temperature.

**Why it matters.** Phase 2 runs at temperature 0 with a fixed seed so repeated runs are
comparable. Through the router they aren't: the llama 3.1 8B router reports have to be
read with that in mind. Voting (`VOTES=3`) needs the opposite: samples at
`VOTE_TEMPERATURE` (0.7) with different seeds. The router can do neither.

**Ask.** Optional `temperature: Option<f32>` and `seed: Option<u64>` on
`RouteCompletionParams`, carried in `CompletionRequest`, and sent by each backend:
Ollama `options.temperature` / `options.seed`, OpenAI-compatible `temperature` / `seed`,
Anthropic `temperature`. Leave them out of the request when unset, so the current
behaviour stays the default.

## 2. Pass a response schema through

**Now.** No backend sends a schema or a JSON mode. The model only sees the schema as text
in the prompt.

**Why it matters.** In the legacy llama 3.1 8B router run, 9 of the 104 validation
rejections were replies that weren't valid JSON (8 fix, 1 diagnose), and 3 plan replies
couldn't be parsed. Most rejections were content mistakes a schema can't prevent (28
numbers outside the evidence or object lists, 16 unknown fields, 10 uncited sentences).
Constrained decoding still removes the JSON class and the retries it costs: Ollama `format`
takes a JSON schema, OpenAI-compatible APIs (including Gemini's) take `response_format`
`{"type": "json_schema", ...}`, and Anthropic takes a forced tool call with the schema as
its input schema. The copilot's `DirectProvider` already does all three.

**Ask.** Optional `response_schema: Option<serde_json::Value>` on the params, mapped per
backend as above. A backend that can't honour it should say so in the response (for
example `schema_enforced: false`) rather than silently ignore it, so the client knows to
keep its own validation strict (the copilot validates every reply regardless).

## 3. Pass Ollama's context size

**Now.** The Ollama backend doesn't send `options.num_ctx`, so Ollama uses its default.
The local Ollama (0.40.13) loaded llama 3.1 8B with a 4096-token context during the
phase 2 runs (`/api/ps` reported `context_length` 4096). Ollama drops the start of a
prompt longer than that, without an error.

**Measured.** In the legacy llama 3.1 8B run (`eval/reports/20261205T160857Z-82b7f8a-router-llama3.1_8b.md`)
no prompt reached the limit: the longest diagnose prompt was 3,625 tokens. That leaves
about 470 tokens for the reply inside 4096, less than `default_max_tokens` (1500), so a
long reply to the longest prompts can be cut short. Evidence lists grow with HYBRID's
candidates and TOOL_HINTS' notes, so the margin shrinks.

**On our side.** Since phase 3 the copilot's direct Ollama path sends
`options.num_ctx` with every call: `OLLAMA_NUM_CTX`, default 8192 (0 sends none). Each
call records the `num_ctx` it sent, and the provider logs a warning, and the report counts
the call, when the prompt plus the largest allowed answer (`LLM_MAX_TOKENS`) exceeds it:
that is the only sign Ollama gives. Every report header states the `num_ctx` the run used
and the context each loaded model reported in `/api/ps`. Router runs can't set it, so their
header says it wasn't sent. llama 3.1 8B is retired from the evals; its phase 2 results
used the 4096 default.

**Ask.** A per-backend `num_ctx` in the TOML config (`[[backends]]`), sent as
`options.num_ctx`.

## 4. Honour Retry-After and a daily quota

**Now.** `BackendError::from_status` (`src/backend/mod.rs:46`) marks 429 and 5xx as
transient, and the router retries them with exponential backoff (`[retry]`:
`max_attempts`, `base_delay_ms`, `max_delay_ms`). It doesn't read a `Retry-After` header,
or Google's `retryDelay` in the error body, and it can't tell a per-minute limit from a
per-day one.

**Why it matters.** On free tiers the backoff is too short: Groq's 8,000 tokens-per-minute
limit returned 429s that outlasted every retry (10 of 18 tickets in the Groq dev subset
were lost to them, `eval/reports/20261205T160859Z-82b7f8a-direct-openai_gpt-oss-120b.md`,
with the copilot's own retries). Gemini's free tier also has a per-day limit (its 429
body names a `...PerDay...` quota), where retrying is pointless.

**Ask.**
- Wait for `Retry-After` (seconds or an HTTP date), or a `retryDelay` in the body, when
  present, capped by the request's latency budget.
- Treat a per-day quota as permanent for that backend until the next day (open its
  breaker), so routing fails over instead of retrying.
- Optional per-backend `rpm` / `rpd` in the config, enforced before sending, as the
  copilot's `RequestLimiter` does for Gemini.

## 5. A Gemini backend

**Now.** Backend kinds are `ollama`, `openai`, `anthropic` and `mock`.

**Ask.** Gemini works through the `openai` kind with
`base_url = "https://generativelanguage.googleapis.com/v1beta/openai"` and the key in
`Authorization: Bearer` ([docs](https://ai.google.dev/gemini-api/docs/openai)), so it may
need no new kind: only items 2 and 4 above, and a documented example config. The copilot
calls it directly with `LLM_PROVIDER=gemini` until then.
