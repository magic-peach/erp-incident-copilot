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


@pytest.mark.parametrize("api", ["anthropic", "openai"])
def test_direct_provider_request_shapes(api: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a-key")
    monkeypatch.setenv("OPENAI_API_KEY", "o-key")
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        if api == "anthropic":
            assert request.headers["x-api-key"] == "a-key"
            return httpx.Response(200, json={"content": [{"type": "text", "text": "hi"}]})
        assert request.headers["authorization"] == "Bearer o-key"
        return httpx.Response(200, json={"choices": [{"message": {"content": "hi"}}]})

    settings = replace(load_settings(), direct_api=api, direct_model="m-1")
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def go() -> str:
        async with DirectProvider(settings, client=client) as p:
            return (await p.complete(Prompt("plan", "hello"))).text

    assert _run(go()) == "hi"
    assert seen["body"]["model"] == "m-1"  # type: ignore[index]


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
