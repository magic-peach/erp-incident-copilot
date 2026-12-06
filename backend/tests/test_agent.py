"""Tests for the agent: prompts, providers, citation enforcement and the investigation loop."""

from __future__ import annotations

import asyncio
import json
import stat
import sys
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from app.agent.investigator import Investigator
from app.agent.prompts import parse_json_object
from app.agent.providers import (
    DirectProvider,
    MockProvider,
    Prompt,
    ProviderError,
    RouterProvider,
    make_provider,
)
from app.agent.reasoner import Reasoner, check_citations, normalize_object
from app.agent.tools import ToolBox
from app.config import load_settings
from app.models import Diagnosis, EvidenceRecord, Ticket, ToolResult

from .conftest import TICKETS


def _ticket(tid: str) -> Ticket:
    return Ticket.model_validate_json((TICKETS / f"{tid}.json").read_text())


def _run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


GOOD = {
    "ticket_id": "T-1102",
    "root_cause": "Plant 1100 has no valuation area assignment [config:T001K/BWKEY=1100#absent].",
    "root_cause_category": "config",
    "root_cause_object": "T001K/BWKEY=1100",
    "evidence": [{"id": "config:T001K/BWKEY=1100#absent", "why": "missing row"}],
    "proposed_fix": {
        "type": "insert_row",
        "description": "Assign valuation area 1100 to company code 1000.",
        "change_set": [
            {
                "op": "insert_row",
                "table": "T001K",
                "key": {"BWKEY": "1100"},
                "values": {"BUKRS": "1000"},
            }
        ],
    },
    "confidence": 0.8,
    "escalate": False,
    "escalation_reason": None,
}
ESCALATION = {
    "ticket_id": "T-1102",
    "root_cause": "Nothing in the evidence explains the symptom.",
    "root_cause_category": "unknown",
    "root_cause_object": None,
    "evidence": [],
    "proposed_fix": None,
    "confidence": 0.1,
    "escalate": True,
    "escalation_reason": "no evidence",
}
RESULTS = [
    ToolResult(
        tool="lookup_config",
        args={},
        records=[
            EvidenceRecord(id="config:T001K/BWKEY=1100#absent", source="T001K", text="No row")
        ],
    )
]


# --------------------------------------------------------------------------- prompts


def test_parse_json_object_handles_fences_and_prose() -> None:
    assert parse_json_object('Sure!\n```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_object('text {"a": {"b": 2}} trailing') == {"a": {"b": 2}}
    with pytest.raises(ValueError):
        parse_json_object("no json here")


def test_normalize_object_ignores_order_and_case() -> None:
    assert normalize_object("t001k/bwkey=1100") == normalize_object("T001K/BWKEY=1100")
    assert normalize_object("X/B=2,A=1") == normalize_object("X/A=1,B=2")


# --------------------------------------------------------------------------- citations


def test_check_citations_accepts_good_diagnosis() -> None:
    pool = {r.id: r for r in RESULTS[0].records}
    assert check_citations(Diagnosis.model_validate(GOOD), pool) == []


def test_check_citations_flags_invented_ids_and_uncited_sentences() -> None:
    pool = {r.id: r for r in RESULTS[0].records}
    bad = {**GOOD, "root_cause": "The plant is missing [config:T001K/BWKEY=9999]. It was deleted."}
    problems = check_citations(Diagnosis.model_validate(bad), pool)
    assert any("never returned" in p for p in problems)
    assert any("without a citation" in p for p in problems)


def test_check_citations_flags_object_not_in_evidence() -> None:
    pool = {r.id: r for r in RESULTS[0].records}
    bad = {**GOOD, "root_cause_object": "T001W/WERKS=1100"}
    assert any(
        "root_cause_object" in p for p in check_citations(Diagnosis.model_validate(bad), pool)
    )


FIX = GOOD["proposed_fix"]


def _reasoner(provider: MockProvider, tools: ToolBox) -> Reasoner:
    return Investigator(tools, provider).reasoner()


def test_reasoner_makes_two_calls_diagnose_then_fix(tools: ToolBox) -> None:
    provider = MockProvider(scripted=[json.dumps(GOOD), json.dumps(FIX)])
    r = _run(_reasoner(provider, tools).diagnose(_ticket("T-1102"), RESULTS))
    assert not r.diagnosis.escalate and r.diagnosis.proposed_fix is not None
    assert [c.purpose for c in r.calls] == ["diagnose#1", "fix#1"]
    assert [p.purpose for p in provider.prompts] == ["diagnose", "fix"]
    assert r.draft is not None and r.fix_attempts[0].ok
    # The fix prompt carries the target's schema, its absent row and the writable tables.
    fix_text = provider.prompts[1].text
    assert "key fields BWKEY" in fix_text and "row does not exist" in fix_text
    assert "CDHDR and E070 are read-only" in fix_text


def test_reasoner_accepts_numbered_references(tools: ToolBox) -> None:
    numbered = {
        "root_cause": "Plant 1100 has no valuation area [E1].",
        "root_cause_category": "config",
        "root_cause_object_index": 1,
        "evidence": [{"ref": 1, "why": "missing row"}],
        "confidence": 0.8,
        "escalate": False,
        "escalation_reason": None,
    }
    provider = MockProvider(scripted=[json.dumps(numbered), json.dumps(FIX)])
    r = _run(_reasoner(provider, tools).diagnose(_ticket("T-1102"), RESULTS))
    assert r.errors == []
    assert r.diagnosis.root_cause_object == "T001K/BWKEY=1100"
    assert "[config:T001K/BWKEY=1100#absent]" in r.diagnosis.root_cause
    assert "E1 [config:T001K/BWKEY=1100#absent]" in provider.prompts[0].text
    assert "O1 T001K/BWKEY=1100 (row does not exist)" in provider.prompts[0].text


def test_reasoner_rejects_numbers_outside_the_lists(tools: ToolBox) -> None:
    bad = {
        "root_cause": "Something [E9].",
        "root_cause_category": "config",
        "root_cause_object_index": 5,
        "evidence": [{"ref": 9, "why": "?"}],
        "confidence": 0.8,
        "escalate": False,
    }
    provider = MockProvider(scripted=[json.dumps(bad), json.dumps(GOOD), json.dumps(FIX)])
    r = _run(_reasoner(provider, tools).diagnose(_ticket("T-1102"), RESULTS))
    assert any("E9 is not in the evidence list" in e for e in r.errors)
    assert any("root_cause_object_index 5" in e for e in r.errors)
    assert not r.diagnosis.escalate


def test_reasoner_retries_after_invented_evidence(tools: ToolBox) -> None:
    invented = {**GOOD, "evidence": [{"id": "config:T001K/BWKEY=7777", "why": "made up"}]}
    provider = MockProvider(scripted=[json.dumps(invented), json.dumps(GOOD), json.dumps(FIX)])
    r = _run(_reasoner(provider, tools).diagnose(_ticket("T-1102"), RESULTS))
    assert not r.diagnosis.escalate and r.diagnosis.root_cause_object == "T001K/BWKEY=1100"
    assert len(r.calls) == 3 and len(r.errors) == 1
    assert "REJECTED" in provider.prompts[1].text and "7777" in provider.prompts[1].text


def test_reasoner_escalates_after_failed_diagnoses(tools: ToolBox) -> None:
    provider = MockProvider(scripted=["not json", json.dumps({**GOOD, "root_cause": "No cite."})])
    r = _run(_reasoner(provider, tools).diagnose(_ticket("T-1102"), RESULTS))
    assert r.diagnosis.escalate and r.diagnosis.root_cause_category == "unknown"
    assert len(r.errors) == 2 and "Validation failed" in (r.diagnosis.escalation_reason or "")
    assert r.draft is None and not r.fix_attempts


def test_fix_retries_with_dry_run_errors(tools: ToolBox) -> None:
    wrong = json.loads(json.dumps(FIX))
    wrong["change_set"][0]["table"] = "NOPE"
    provider = MockProvider(scripted=[json.dumps(GOOD), json.dumps(wrong), json.dumps(FIX)])
    r = _run(_reasoner(provider, tools).diagnose(_ticket("T-1102"), RESULTS))
    assert any("unknown table NOPE" in e for e in r.errors)
    assert [a.ok for a in r.fix_attempts] == [False, True]
    assert "FAILED THE DRY RUN" in provider.prompts[2].text and "NOPE" in provider.prompts[2].text
    assert not r.diagnosis.escalate


def test_fix_that_never_passes_escalates(tools: ToolBox) -> None:
    wrong = json.loads(json.dumps(FIX))
    wrong["change_set"][0]["key"] = {"WERKS": "1100"}
    provider = MockProvider(scripted=[json.dumps(GOOD)] + [json.dumps(wrong)] * 3)
    r = _run(_reasoner(provider, tools).diagnose(_ticket("T-1102"), RESULTS))
    assert len(r.fix_attempts) == 3 and not any(a.ok for a in r.fix_attempts)
    assert r.diagnosis.escalate
    assert "no change set passed the dry run" in (r.diagnosis.escalation_reason or "")


def test_fix_can_pick_a_suggestion(tools: ToolBox) -> None:
    pick = {"suggestion": "S1", "type": "insert_row", "description": "copy", "change_set": []}
    provider = MockProvider(scripted=[json.dumps(GOOD), json.dumps(pick)])
    r = _run(_reasoner(provider, tools).diagnose(_ticket("T-1102"), RESULTS))
    assert r.suggestions and r.fix_attempts[0].ok
    assert r.fix_attempts[0].matched_suggestion == "S1"
    assert "S1 (" in provider.prompts[1].text


def test_low_confidence_becomes_escalation_with_handover(tools: ToolBox) -> None:
    provider = MockProvider(scripted=[json.dumps({**GOOD, "confidence": 0.4}), json.dumps(FIX)])
    r = _run(_reasoner(provider, tools).diagnose(_ticket("T-1102"), RESULTS))
    d = r.diagnosis
    assert d.escalate and r.draft is not None and r.draft.confidence == 0.4
    reason = d.escalation_reason or ""
    assert "below the 0.60 threshold" in reason and "Checked: lookup_config" in reason
    assert "T001K/BWKEY=1100" in reason


# --------------------------------------------------------------------------- investigator


def test_investigator_respects_tool_budget(tools: ToolBox) -> None:
    def planner(prompt: Prompt) -> str:
        if prompt.purpose == "diagnose":
            return json.dumps({**GOOD, "ticket_id": "T-1102"})
        if prompt.purpose == "fix":
            return json.dumps(FIX)
        calls = [
            {"tool": "lookup_config", "args": {"table": "T001W", "filters": {"WERKS": str(i)}}}
            for i in range(20)
        ]
        return json.dumps({"calls": calls, "done": False})

    seen: list[str] = []
    provider = MockProvider(scripted=[planner] * 10)
    inv = Investigator(tools, provider, on_tool_call=lambda r: seen.append(r.tool))
    result = _run(inv.investigate(_ticket("T-1102")))
    assert len(result.tool_results) == 8 and len(seen) == 8


def test_investigator_skips_duplicate_calls_and_stops(tools: ToolBox) -> None:
    same = json.dumps({"calls": [{"tool": "get_idoc_status", "args": {"idoc_number": "4711"}}]})
    provider = MockProvider(scripted=[same, same, json.dumps(ESCALATION)])
    result = _run(Investigator(tools, provider).investigate(_ticket("T-1102")))
    assert len(result.tool_results) == 1
    assert [c.purpose for c in result.llm_calls] == ["plan#1", "plan#2", "diagnose#1"]


def test_investigator_handles_unparseable_plan(tools: ToolBox) -> None:
    provider = MockProvider(
        scripted=["I think we should look at the logs", "still no json", json.dumps(ESCALATION)]
    )
    result = _run(Investigator(tools, provider).investigate(_ticket("T-1102")))
    assert result.tool_results == [] and result.diagnosis.escalate
    assert any("plan round 1 attempt 2" in e for e in result.validation_errors)
    assert "NOT VALID JSON" in provider.prompts[1].text


def test_investigator_recovers_from_one_bad_plan(tools: ToolBox) -> None:
    plan = json.dumps(
        {
            "calls": [
                {"tool": "lookup_config", "args": {"table": "T001K", "filters": {"BWKEY": "1100"}}}
            ],
            "done": True,
        }
    )
    provider = MockProvider(scripted=["{broken", plan, json.dumps(GOOD), json.dumps(FIX)])
    result = _run(Investigator(tools, provider).investigate(_ticket("T-1102")))
    assert len(result.tool_results) == 1 and not result.diagnosis.escalate


def test_mock_policy_end_to_end(tools: ToolBox) -> None:
    result = _run(Investigator(tools, MockProvider()).investigate(_ticket("T-1001")))
    d = result.diagnosis
    assert d.root_cause_object == "VARID/REPORT=ZFI_PERIOD_CLOSE,VARIANT=MEC_2026"
    assert not d.escalate and d.proposed_fix is not None
    assert len(result.tool_results) <= 8


def test_mock_policy_escalates_foreign_system(tools: ToolBox) -> None:
    result = _run(Investigator(tools, MockProvider()).investigate(_ticket("T-1502")))
    assert result.diagnosis.escalate and "ECC-PRD" in (result.diagnosis.escalation_reason or "")


# --------------------------------------------------------------------------- providers


def test_make_provider_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    s = load_settings()
    assert isinstance(make_provider(replace(s, llm_provider="mock")), MockProvider)
    with pytest.raises(ProviderError, match="no direct fallback"):
        make_provider(replace(s, llm_provider="router", router_bin="/nonexistent"))
    with pytest.raises(ProviderError):
        make_provider(replace(s, llm_provider="banana"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    fallback = make_provider(replace(s, llm_provider="router", router_bin="/nonexistent"))
    assert isinstance(fallback, DirectProvider)


SCHEMA = {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"]}


def _direct(api: str, handler, monkeypatch: pytest.MonkeyPatch, **kw) -> DirectProvider:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a-key")
    monkeypatch.setenv("OPENAI_API_KEY", "o-key")
    monkeypatch.setenv("GROQ_API_KEY", "g-key")
    settings = replace(load_settings(), direct_api=api, direct_model="m-1", seed=7, **kw)
    return DirectProvider(
        settings, client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )


def _complete(provider: DirectProvider, schema: dict | None = SCHEMA):  # type: ignore[no-untyped-def, type-arg]
    async def go():  # type: ignore[no-untyped-def]
        async with provider as p:
            return await p.complete(Prompt("diagnose", "hello", schema=schema))

    return _run(go())


def test_anthropic_enforces_schema_as_forced_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}  # type: ignore[type-arg]

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        assert request.headers["x-api-key"] == "a-key"
        return httpx.Response(
            200,
            json={
                "content": [{"type": "tool_use", "name": "reply", "input": {"a": 1}}],
                "usage": {"input_tokens": 11, "output_tokens": 3},
            },
        )

    c = _complete(_direct("anthropic", handler, monkeypatch))
    assert json.loads(c.text) == {"a": 1}
    assert seen["tool_choice"] == {"type": "tool", "name": "reply"}
    assert seen["tools"][0]["input_schema"] == SCHEMA and seen["temperature"] == 0
    assert (c.prompt_tokens, c.completion_tokens, c.tokens_estimated) == (11, 3, False)


def test_openai_falls_back_from_json_schema_to_json_object(monkeypatch: pytest.MonkeyPatch) -> None:
    formats: list = []  # type: ignore[type-arg]

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        formats.append(body.get("response_format", {}).get("type"))
        assert body["seed"] == 7
        if body.get("response_format", {}).get("type") == "json_schema":
            return httpx.Response(400, json={"error": {"message": "response_format not supported"}})
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"a": 2}'}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 5},
            },
        )

    c = _complete(_direct("openai", handler, monkeypatch))
    assert formats == ["json_schema", "json_object"] and json.loads(c.text) == {"a": 2}
    assert c.prompt_tokens == 20 and not c.tokens_estimated


def test_openai_retries_without_temperature(monkeypatch: pytest.MonkeyPatch) -> None:
    temps: list = []  # type: ignore[type-arg]

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        temps.append("temperature" in body)
        if "temperature" in body:
            return httpx.Response(400, json={"error": {"message": "temperature is not supported"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    c = _complete(_direct("openai", handler, monkeypatch))
    assert temps == [True, False] and c.tokens_estimated


def test_openai_compatible_uses_base_url_and_named_key(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://example.test/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer g-key"
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    p = _direct(
        "openai_compatible",
        handler,
        monkeypatch,
        direct_base_url="https://example.test/v1",
        direct_api_key_env="GROQ_API_KEY",
    )
    assert _complete(p).text == "{}"


def test_ollama_passes_schema_as_format(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}  # type: ignore[type-arg]

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "message": {"content": '{"a": 3}'},
                "prompt_eval_count": 30,
                "eval_count": 4,
            },
        )

    c = _complete(_direct("ollama", handler, monkeypatch))
    assert seen["format"] == SCHEMA and seen["options"]["temperature"] == 0
    assert seen["options"]["seed"] == 7 and c.prompt_tokens == 30
    # num_ctx defaults to 8192 and is recorded on the call.
    assert seen["options"]["num_ctx"] == 8192 and c.num_ctx == 8192 and not c.context_tight


def test_ollama_warns_when_prompt_and_answer_exceed_num_ctx(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("OLLAMA_NUM_CTX", "4096")

    def handler(request: httpx.Request) -> httpx.Response:
        body = {"message": {"content": "{}"}, "prompt_eval_count": 3625, "eval_count": 9}
        return httpx.Response(200, json=body)

    with caplog.at_level("WARNING"):
        c = _complete(_direct("ollama", handler, monkeypatch))
    # 3625 prompt tokens + 1500 allowed answer tokens > 4096
    assert c.num_ctx == 4096 and c.context_tight
    assert "num_ctx 4096" in caplog.text


def test_num_ctx_zero_sends_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OLLAMA_NUM_CTX", "0")
    seen: dict = {}  # type: ignore[type-arg]

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        body = {"message": {"content": "{}"}, "prompt_eval_count": 9000, "eval_count": 9}
        return httpx.Response(200, json=body)

    c = _complete(_direct("ollama", handler, monkeypatch))
    assert "num_ctx" not in seen["options"] and c.num_ctx is None and not c.context_tight


def test_direct_provider_wraps_http_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a-key")

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def go() -> None:
        async with DirectProvider(load_settings(), client=client) as p:
            await p.complete(Prompt("plan", "hello"))

    with pytest.raises(ProviderError, match="anthropic call failed"):
        _run(go())


def test_router_provider_over_stdio(tmp_path: Path) -> None:
    """Spawn a fake MCP router over stdio and check the outcome is mapped."""
    script = tmp_path / "router"
    fake = Path(__file__).with_name("fake_router.py")
    script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake}" "$@"\n')
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    settings = replace(
        load_settings(),
        router_bin=str(script),
        runtime_dir=tmp_path,
        router_task_type="chat",
        max_tokens=321,
    )

    async def go():  # type: ignore[no-untyped-def]
        async with RouterProvider(settings) as p:
            return await p.complete(Prompt("plan", "investigate this ticket"))

    c = _run(go())
    assert (c.provider, c.backend, c.model, c.failovers) == ("router", "fake-groq", "fake-model", 1)
    assert c.latency_ms == 12.5
    assert json.loads(c.text) == {
        "echo": "investigate this tic",
        "task_type": "chat",
        "max_tokens": 321,
    }


def test_direct_provider_waits_out_rate_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.agent import providers

    waits: list[float] = []

    async def no_sleep(s: float) -> None:
        waits.append(s)

    monkeypatch.setattr(providers.asyncio, "sleep", no_sleep)
    calls = iter(
        [
            httpx.Response(429, headers={"x-ratelimit-reset-tokens": "1m2.5s"}),
            httpx.Response(429, headers={"retry-after": "3"}),
            httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]}),
        ]
    )
    c = _complete(_direct("openai", lambda r: next(calls), monkeypatch))
    assert c.text == "{}" and waits == [62.5, 3.0]


def test_rate_limit_wait_parses_durations_and_caps() -> None:
    from app.agent.providers import rate_limit_wait

    assert rate_limit_wait(httpx.Headers({"x-ratelimit-reset-tokens": "450ms"}), 0) == 0.5
    assert rate_limit_wait(httpx.Headers({"retry-after": "9999"}), 0) == 120.0
    assert rate_limit_wait(httpx.Headers({}), 2) == 8.0


def test_gemini_mode_uses_openai_endpoint_key_and_model(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}  # type: ignore[type-arg]

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    monkeypatch.setenv("GEMINI_API_KEY", "gm-key")
    # A seed is set, as replay.py always does: Gemini's endpoint rejects "seed", so it's dropped.
    settings = replace(load_settings(), direct_api="gemini", direct_model="", seed=3)
    p = DirectProvider(settings, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    _complete(p)
    assert seen["url"] == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    assert seen["auth"] == "Bearer gm-key" and seen["model"] == settings.gemini_model
    assert seen["response_format"]["type"] == "json_schema"
    assert "seed" not in seen


def test_daily_quota_429_stops_instead_of_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.agent.providers import DailyQuotaExhausted

    body = {
        "error": {
            "status": "RESOURCE_EXHAUSTED",
            "details": [
                {"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}
            ],
        }
    }
    p = _direct("openai", lambda r: httpx.Response(429, json=body), monkeypatch)
    with pytest.raises(DailyQuotaExhausted):
        _complete(p)


def test_retry_delay_from_the_error_body() -> None:
    from app.agent.providers import rate_limit_wait

    body = '[{"error": {"details": [{"@type": "x.RetryInfo", "retryDelay": "17s"}]}}]'
    assert rate_limit_wait(httpx.Headers({}), 0, body) == 17.0


def test_request_limiter_waits_per_minute_and_stops_per_day(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent import providers
    from app.agent.providers import DailyQuotaExhausted, RequestLimiter

    now = [0.0]
    slept: list[float] = []

    async def fake_sleep(s: float) -> None:
        slept.append(s)
        now[0] += s

    monkeypatch.setattr(providers.asyncio, "sleep", fake_sleep)
    lim = RequestLimiter(rpm=2, rpd=3, clock=lambda: now[0])

    async def go() -> None:
        await lim.acquire()
        await lim.acquire()
        await lim.acquire()  # third in the same minute waits
        with pytest.raises(DailyQuotaExhausted):
            await lim.acquire()

    _run(go())
    assert slept and 59.0 < slept[0] <= 60.1


def test_prompt_sample_offsets_the_seed_and_sets_temperature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list = []  # type: ignore[type-arg]

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["options"])
        return httpx.Response(200, json={"message": {"content": "{}"}})

    p = _direct("ollama", handler, monkeypatch)

    async def go() -> None:
        async with p:
            await p.complete(Prompt("diagnose", "x", temperature=0.7, sample=0))
            await p.complete(Prompt("diagnose", "x", temperature=0.7, sample=1))

    _run(go())
    assert [o["temperature"] for o in seen] == [0.7, 0.7]
    assert seen[0]["seed"] == 7 and seen[1]["seed"] == 7 + 7919


def test_provider_errors_name_the_exception_type() -> None:
    from app.agent.providers import _describe

    assert _describe(httpx.ReadTimeout("")) == "ReadTimeout"
    assert _describe(ValueError("bad")) == "ValueError: bad"


def test_plan_schema_declares_every_tool_argument() -> None:
    import inspect

    from app.agent.prompts import TOOL_ARGS_SCHEMA

    declared = set(TOOL_ARGS_SCHEMA["properties"])
    for name in (
        "get_job_log",
        "get_short_dumps",
        "lookup_config",
        "get_user_authorizations",
        "get_idoc_status",
        "get_master_data",
        "search_logs",
    ):
        params = set(inspect.signature(getattr(ToolBox, name)).parameters) - {"self"}
        assert params <= declared, (name, params - declared)


def test_no_schema_has_a_bare_object() -> None:
    """Gemini's structured output returns {} for an object with no declared fields."""
    from app.agent import prompts

    bare: list[str] = []

    def walk(node: object, path: str) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object" and not {"properties", "additionalProperties"} & set(
                node
            ):
                bare.append(path)
            for k, v in node.items():
                walk(v, f"{path}.{k}")
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{path}[{i}]")

    for name in dir(prompts):
        if name.endswith("_SCHEMA"):
            walk(getattr(prompts, name), name)
    assert bare == []
