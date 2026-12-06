"""Hybrid candidates, voting and the verifier: each can only add checks."""

from __future__ import annotations

import json
from typing import Any

from app.agent.investigator import AgentLimits, Investigator
from app.agent.providers import MockProvider, Prompt
from app.agent.reasoner import Reasoner
from app.agent.tools import ToolBox
from app.config import Features
from app.models import EvidenceRecord, ToolResult

from .test_agent import FIX, GOOD, RESULTS, _run, _ticket

DECOY = "config:T001W/WERKS=1100"
RESULTS2 = [
    *RESULTS,
    ToolResult(
        tool="lookup_config",
        args={},
        records=[EvidenceRecord(id=DECOY, source="T001W", text="T001W/WERKS=1100: NAME1=Pune")],
    ),
]
CAND_T001K = {
    "rule": "config",
    "category": "config",
    "object": "T001K/BWKEY=1100",
    "cited": ["config:T001K/BWKEY=1100#absent"],
    "fix_type": "insert_row",
    "change_set": FIX["change_set"],
    "rationale": "No valuation area [config:T001K/BWKEY=1100#absent].",
}
CAND_DECOY = {**CAND_T001K, "object": "T001W/WERKS=1100", "cited": [DECOY], "change_set": []}


def _reasoner(provider: MockProvider, tools: ToolBox, **features: Any) -> Reasoner:
    r = Investigator(tools, provider, limits=AgentLimits(features=Features(**features))).reasoner()
    return r


def _with_candidates(r: Reasoner, cands: list[dict[str, Any]]) -> Reasoner:
    r.tools.candidates = lambda ticket, records: [dict(c) for c in cands]
    return r


def _hybrid_reply(obj_index: int, chosen: str | None, **kw: Any) -> str:
    return json.dumps(
        {
            "root_cause": "Plant 1100 has no valuation area [E1].",
            "root_cause_category": "config",
            "root_cause_object_index": obj_index,
            "evidence": [{"ref": 1, "why": "missing row"}],
            "confidence": 0.8,
            "escalate": False,
            "escalation_reason": None,
            "candidate_verdicts": [{"candidate": "C1", "verdict": "confirm", "why": "[E1]"}],
            "chosen_candidate": chosen,
            **kw,
        }
    )


# --------------------------------------------------------------------------- hybrid


def test_hybrid_shows_candidates_and_records_kept_path(tools: ToolBox) -> None:
    provider = MockProvider(scripted=[_hybrid_reply(1, "C1"), json.dumps({"suggestion": "R1"})])
    r = _with_candidates(_reasoner(provider, tools, hybrid=True), [CAND_T001K])
    out = _run(r.diagnose(_ticket("T-1102"), RESULTS))
    text = provider.prompts[0].text
    assert "C1 (rule 'config'): category config, object O1 T001K/BWKEY=1100; cites E1" in text
    assert "candidate_verdicts" in json.dumps(provider.prompts[0].schema)
    assert out.hybrid is not None and out.hybrid["path"] == "kept"
    # The confirmed rule's change set is offered (dry-run checked) and can be picked.
    assert "R1 (" in provider.prompts[1].text
    assert not out.diagnosis.escalate and out.fix_attempts[0].matched_suggestion == "R1"


def test_hybrid_model_can_reject_a_decoy_candidate(tools: ToolBox) -> None:
    # The decoy's cited record is kept first, so it is E1/O1 and T001K is E2/O2.
    reply = _hybrid_reply(
        2,
        None,
        root_cause="Plant 1100 has no valuation area [E2].",
        evidence=[{"ref": 2, "why": "missing row"}],
        candidate_verdicts=[{"candidate": "C1", "verdict": "reject", "why": "plant exists [E1]"}],
    )
    provider = MockProvider(scripted=[reply, json.dumps(FIX)])
    r = _with_candidates(_reasoner(provider, tools, hybrid=True), [CAND_DECOY])
    out = _run(r.diagnose(_ticket("T-1102"), RESULTS2))
    assert out.hybrid is not None and out.hybrid["path"] == "own"
    assert out.diagnosis.root_cause_object == "T001K/BWKEY=1100"


def test_hybrid_drops_candidates_for_objects_no_tool_returned(tools: ToolBox) -> None:
    ghost = {**CAND_T001K, "object": "T001W/WERKS=9999"}
    provider = MockProvider(scripted=[json.dumps(GOOD), json.dumps(FIX)])
    r = _with_candidates(_reasoner(provider, tools, hybrid=True), [ghost])
    out = _run(r.diagnose(_ticket("T-1102"), RESULTS))
    assert "Rule-based candidates" not in provider.prompts[0].text and out.hybrid is None


def test_hybrid_answer_still_goes_through_validation(tools: ToolBox) -> None:
    invented = _hybrid_reply(1, "C1", root_cause="It is the plant [E7].")
    provider = MockProvider(scripted=[invented, invented])
    r = _with_candidates(_reasoner(provider, tools, hybrid=True), [CAND_T001K])
    out = _run(r.diagnose(_ticket("T-1102"), RESULTS))
    assert out.diagnosis.escalate and any("E7 is not in the evidence list" in e for e in out.errors)


# --------------------------------------------------------------------------- voting


def _diag(conf: float = 0.8, obj: str = "T001K/BWKEY=1100") -> str:
    return json.dumps({**GOOD, "confidence": conf, "root_cause_object": obj})


def test_unanimous_vote_keeps_confidence(tools: ToolBox) -> None:
    provider = MockProvider(scripted=[_diag(0.7), _diag(0.9), _diag(0.8), json.dumps(FIX)])
    out = _run(_reasoner(provider, tools, votes=3).diagnose(_ticket("T-1102"), RESULTS))
    assert out.vote_agreement == 1.0 and out.draft is not None and out.draft.confidence == 0.9
    diag = [p for p in provider.prompts if p.purpose == "diagnose"]
    assert [p.temperature for p in diag] == [0.7, 0.7, 0.7] and [p.sample for p in diag] == [
        0,
        1,
        2,
    ]
    assert not out.diagnosis.escalate
    assert [c.purpose for c in out.calls] == [
        "diagnose#v1.1",
        "diagnose#v2.1",
        "diagnose#v3.1",
        "fix#1",
    ]


def test_two_of_three_lowers_confidence(tools: ToolBox) -> None:
    provider = MockProvider(
        scripted=[_diag(0.8), _diag(0.9, "T001W/WERKS=1100"), _diag(0.8), json.dumps(FIX)]
    )
    out = _run(_reasoner(provider, tools, votes=3).diagnose(_ticket("T-1102"), RESULTS2))
    assert out.vote_agreement == 2 / 3
    assert out.draft is not None and out.draft.confidence == round(0.8 * 0.85, 4)
    assert out.draft.root_cause_object == "T001K/BWKEY=1100"


def test_no_majority_escalates_with_competing_hypotheses(tools: ToolBox) -> None:
    provider = MockProvider(
        scripted=[_diag(0.8), _diag(0.8, "T001W/WERKS=1100"), json.dumps({"escalate": "x"}), "bad"]
    )
    out = _run(_reasoner(provider, tools, votes=3).diagnose(_ticket("T-1102"), RESULTS2))
    reason = out.diagnosis.escalation_reason or ""
    assert out.diagnosis.escalate and "Competing hypotheses" in reason
    assert "T001W/WERKS=1100" in reason and out.vote_agreement == 1 / 3
    assert not out.fix_attempts


# --------------------------------------------------------------------------- verifier


def _verdict(explained: bool, verdict: str = "accept", kind: str = "error") -> str:
    return json.dumps(
        {
            "checks": [{"ref": "V1", "kind": kind, "explained": explained, "why": "x"}],
            "verdict": verdict,
        }
    )


def test_verifier_accepts_and_sees_the_dry_run_diff(tools: ToolBox) -> None:
    provider = MockProvider(scripted=[json.dumps(GOOD), json.dumps(FIX), _verdict(True)])
    out = _run(_reasoner(provider, tools, verifier=True).diagnose(_ticket("T-1102"), RESULTS))
    verify = provider.prompts[2]
    assert verify.purpose == "verify" and "T001K/BWKEY=1100: inserted" in verify.text
    assert "V1 [config:T001K/BWKEY=1100#absent]" in verify.text
    assert not out.diagnosis.escalate and out.fix_attempts[0].verifier == {
        "verdict": "accept",
        "unexplained": [],
        "notes": [],
    }


def test_verifier_rejection_gets_one_more_fix_attempt(tools: ToolBox) -> None:
    provider = MockProvider(
        scripted=[
            json.dumps(GOOD),
            json.dumps(FIX),
            _verdict(False),
            json.dumps(FIX),
            _verdict(True),
        ]
    )
    out = _run(_reasoner(provider, tools, verifier=True).diagnose(_ticket("T-1102"), RESULTS))
    assert [a.ok for a in out.fix_attempts] == [False, True]
    assert "REVIEWER REJECTED" in provider.prompts[3].text and not out.diagnosis.escalate


def test_two_verifier_rejections_escalate_with_notes(tools: ToolBox) -> None:
    provider = MockProvider(
        scripted=[
            json.dumps(GOOD),
            json.dumps(FIX),
            _verdict(False),
            json.dumps(FIX),
            _verdict(False),
        ]
    )
    out = _run(_reasoner(provider, tools, verifier=True).diagnose(_ticket("T-1102"), RESULTS))
    assert out.diagnosis.escalate and "review found cited errors" in (
        out.diagnosis.escalation_reason or ""
    )
    assert len(out.fix_attempts) == 2 and not any(a.ok for a in out.fix_attempts)


def test_verifier_missing_check_or_bad_json_is_a_rejection(tools: ToolBox) -> None:
    empty = json.dumps({"checks": [], "verdict": "accept"})
    provider = MockProvider(
        scripted=[json.dumps(GOOD), json.dumps(FIX), empty, json.dumps(FIX), "not json"]
    )
    out = _run(_reasoner(provider, tools, verifier=True).diagnose(_ticket("T-1102"), RESULTS))
    assert out.diagnosis.escalate
    assert "did not cover" in out.fix_attempts[0].problems[0]


def test_verifier_never_sees_a_fix_that_failed_the_dry_run(tools: ToolBox) -> None:
    bad = json.loads(json.dumps(FIX))
    bad["change_set"][0]["table"] = "NOPE"
    seen: list[Prompt] = []

    def answer(p: Prompt) -> str:
        seen.append(p)
        return {"diagnose": json.dumps(GOOD), "fix": json.dumps(bad)}.get(p.purpose, _verdict(True))

    provider = MockProvider(scripted=[answer] * 6)
    out = _run(_reasoner(provider, tools, verifier=True).diagnose(_ticket("T-1102"), RESULTS))
    assert out.diagnosis.escalate and all(p.purpose != "verify" for p in seen)


def test_verifier_needs_at_least_one_error_but_ignores_context(tools: ToolBox) -> None:
    # Every cited record marked context: nothing for the fix to address, so it's rejected.
    only_context = _verdict(True, kind="context")
    provider = MockProvider(
        scripted=[json.dumps(GOOD), json.dumps(FIX), only_context, json.dumps(FIX), only_context]
    )
    out = _run(_reasoner(provider, tools, verifier=True).diagnose(_ticket("T-1102"), RESULTS))
    assert out.diagnosis.escalate
    assert "no error among the cited records" in out.fix_attempts[0].problems[0]
    # A context record left "unexplained" doesn't reject when an error is explained.
    two = {**GOOD, "evidence": [*GOOD["evidence"], {"id": DECOY, "why": "plant"}]}
    reply = json.dumps(
        {
            "checks": [
                {"ref": "V1", "kind": "error", "explained": True, "why": "x"},
                {"ref": "V2", "kind": "context", "explained": False, "why": "x"},
            ],
            "verdict": "accept",
        }
    )
    provider = MockProvider(scripted=[json.dumps(two), json.dumps(FIX), reply])
    out = _run(_reasoner(provider, tools, verifier=True).diagnose(_ticket("T-1102"), RESULTS2))
    assert not out.diagnosis.escalate and out.fix_attempts[0].verifier["verdict"] == "accept"
