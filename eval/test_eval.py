"""Tests for the eval code: scoring stages, aggregation, calibration, cassettes, oracle."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

EVAL = Path(__file__).resolve().parent
REPO = EVAL.parent
sys.path.insert(0, str(EVAL))
sys.path.insert(0, str(REPO / "backend"))

from cassette import CassetteMiss, CassetteProvider, RecordingProvider  # noqa: E402
from metrics import METRICS, ece, flips, summarize  # noqa: E402
from replay import oracle_results, split_ids  # noqa: E402
from scoring import Score, provider_error_kind, rejection_kind  # noqa: E402
from threshold import outcome  # noqa: E402

from app.agent.providers import Completion, MockProvider, Prompt, ProviderError  # noqa: E402
from app.agent.tools import ToolBox  # noqa: E402
from app.main import load_tickets  # noqa: E402

GEN = REPO / "data" / "gen"


def _s(**kw) -> Score:  # type: ignore[no-untyped-def]
    base = dict(
        ticket_id="T",
        run=1,
        passed=True,
        reason="",
        failure_kind="",
        category_ok=True,
        object_ok=True,
        escalated=False,
        should_escalate=False,
        confidence=0.8,
    )
    return Score(**{**base, **kw})


def test_rejection_and_provider_error_kinds() -> None:
    assert rejection_kind(
        "diagnose attempt 1: these evidence IDs were never returned by a tool: x"
    ) == ("diagnose: invented evidence ID")
    assert (
        rejection_kind("fix attempt 2: op 1 (insert_row): CDHDR is read-only")
        == "fix: dry run: read-only table"
    )
    assert (
        rejection_kind("diagnose attempt 1: output is not valid JSON: x")
        == "diagnose: invalid JSON"
    )
    assert provider_error_kind("HTTP 429 Too Many Requests") == "rate limited (429)"
    assert provider_error_kind("MCP call timed out after 120s") == "timeout"
    assert provider_error_kind("tool_use_failed (400)") == "bad request (400)"


def test_summary_mean_min_max_over_runs() -> None:
    scores = [
        _s(run=1, ticket_id="a"),
        _s(run=1, ticket_id="b", passed=False),
        _s(run=2, ticket_id="a"),
        _s(run=2, ticket_id="b"),
    ]
    passed = summarize(scores, {"passed": METRICS["passed"]})[0]
    assert passed.per_run == [(1, 2), (2, 2)]
    assert passed.cell() == "75% (min 50%, max 100%; 1/2, 2/2)"
    assert flips(scores) == {"a": (2, 2), "b": (1, 2)}


def test_ece_of_a_perfectly_calibrated_and_an_overconfident_model() -> None:
    good = [_s(draft_confidence=0.75, draft_object_ok=i < 3) for i in range(4)]
    assert ece(good)[0] == pytest.approx(0.0)
    over = [_s(draft_confidence=0.95, draft_object_ok=False) for _ in range(4)]
    assert ece(over)[0] == pytest.approx(0.95)


def test_threshold_outcome() -> None:
    right = _s(
        draft_made=True,
        draft_confidence=0.55,
        draft_object_ok=True,
        fix_type_ok=True,
        fix_valid_attempt=1,
    )
    assert outcome(right, 0.5) and not outcome(right, 0.6)
    esc = _s(
        should_escalate=True,
        draft_made=True,
        draft_confidence=0.55,
        fix_valid_attempt=1,
    )
    assert outcome(esc, 0.6) and not outcome(esc, 0.5)


def test_cassette_records_and_replays(tmp_path: Path) -> None:
    path = tmp_path / "c.json.gz"
    prompt = Prompt("plan", "hello", context={"ticket": None})

    class Fixed(MockProvider):
        async def complete(self, prompt: Prompt) -> Completion:
            if prompt.text == "boom":
                raise ProviderError("HTTP 429")
            return Completion(
                "{}",
                "p",
                "b",
                "m",
                1.0,
                prompt_tokens=3,
                completion_tokens=1,
                tokens_estimated=False,
            )

    async def record() -> None:
        async with RecordingProvider(Fixed(), path, {"x": 1}) as p:
            await p.complete(prompt)
            with pytest.raises(ProviderError):
                await p.complete(Prompt("plan", "boom"))

    asyncio.run(record())
    replay = CassetteProvider(path)
    c = asyncio.run(replay.complete(prompt))
    assert (c.text, c.prompt_tokens, c.model) == ("{}", 3, "m")
    with pytest.raises(ProviderError, match="429"):
        asyncio.run(replay.complete(Prompt("plan", "boom")))
    with pytest.raises(CassetteMiss):
        asyncio.run(replay.complete(Prompt("plan", "changed")))


@pytest.mark.skipif(not GEN.is_dir(), reason="data/gen not generated")
def test_oracle_evidence_has_the_labels_and_fixed_decoys() -> None:
    truth = json.loads((GEN / "ground_truth.json").read_text())["tickets"]
    tools = ToolBox(GEN / "landscape")
    tickets = load_tickets(GEN / "tickets")
    tid = next(t for t in split_ids("dev") if not truth[t]["should_escalate"])
    a = oracle_results(tickets[tid], truth[tid], tools, 8, 0)
    b = oracle_results(tickets[tid], truth[tid], tools, 8, 0)
    ids = [r.id for r in a[0].records]
    assert ids == [r.id for r in b[0].records]
    for key in truth[tid]["key_evidence"]:
        assert key in ids
    assert len(ids) >= 8 + 1


def test_counting_provider_enforces_the_budget() -> None:
    from replay import BudgetExhausted, CountingProvider

    p = CountingProvider(MockProvider(scripted=["{}"] * 5), limit=2)
    prompt = Prompt("plan", "x")
    asyncio.run(p.complete(prompt))
    asyncio.run(p.complete(prompt))
    with pytest.raises(BudgetExhausted):
        asyncio.run(p.complete(prompt))
    assert p.used == 2


def test_correct_change_matches_the_labelled_row() -> None:
    from scoring import correct_change

    gt = {
        "should_escalate": False,
        "root_cause_object": "T001K/BWKEY=1100",
        "expected_fix_type": "insert_row",
        "expected_change_set": None,
    }
    ok = [{"op": "insert_row", "table": "T001K", "key": {"BWKEY": "1100"}, "values": {}}]
    wrong = [{"op": "insert_row", "table": "T001K", "key": {"BWKEY": "9999"}, "values": {}}]
    assert correct_change(ok, gt) and not correct_change(wrong, gt)
    assert not correct_change(ok, {**gt, "should_escalate": True})


def test_stopped_run_resumes_without_redoing_tickets(tmp_path: Path) -> None:
    import os
    import subprocess

    env = {**os.environ, "EVAL_REPORTS_DIR": str(tmp_path), "LLM_PROVIDER": "mock"}
    ids = split_ids("dev")[:6]
    cmd = [
        sys.executable,
        str(EVAL / "replay.py"),
        "--split",
        "dev",
        "--max-calls",
        "8",
    ]
    first = subprocess.run([*cmd, "--tickets", *ids], env=env, capture_output=True, text=True)
    assert first.returncode == 3, first.stderr
    (run_id,) = [d.name for d in (tmp_path / ".runs").iterdir()]
    done = len((tmp_path / ".runs" / run_id / "scores.jsonl").read_text().splitlines())
    assert 0 < done < 6
    assert len(list(tmp_path.glob("*-partial.md"))) == 1
    second = subprocess.run(
        [
            sys.executable,
            str(EVAL / "replay.py"),
            "--resume",
            run_id,
            "--max-calls",
            "200",
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    assert second.returncode == 0, second.stderr
    assert "(6 of 6 ticket runs done)" in second.stdout
    assert not (tmp_path / ".runs" / run_id).exists()
    final = [p for p in tmp_path.glob("*.md") if "partial" not in p.name and p.name != "INDEX.md"]
    (report,) = final
    text = report.read_text()
    assert "| Session 1 |" in text and "| Session 2 |" in text


def test_ablation_maps_recorded_flags_to_configs() -> None:
    from ablation import config_of

    assert config_of({"features": {"votes": 1}}) == "baseline"
    full = {"tool_hints": True, "hybrid": True, "votes": 3, "verifier": True}
    assert config_of({"features": full}) == "full"
    assert config_of({"features": {**full, "hybrid": False}}) == "custom"


def test_rejection_kinds_seen_in_the_llama_run() -> None:
    assert rejection_kind("diagnose attempt 1: E2 cited, but the evidence list is empty") == (
        "diagnose: number outside the lists"
    )
    assert rejection_kind("fix attempt 2: op 1 (update_row): T001 has no field AFKURS") == (
        "fix: dry run: unknown table or field"
    )
    msg = (
        "fix attempt 1: op 1 (update_row): AGR_1251 {'AGR_NAME': 'Z', 'FIELD': 'BWART'} "
        "VALUES is ['101', '261'], not '101, 261'"
    )
    assert rejection_kind(msg) == "fix: dry run: old value mismatch"


def test_gemini_quota_counts_todays_sessions_once_per_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import replay
    from replay import CountingProvider, DailyQuotaExhausted

    monkeypatch.setattr(replay, "REPORTS", tmp_path)
    # 2026-12-06 07:30 UTC is still 2026-12-05 in Pacific time; 08:30 UTC is the 6th.
    old = {"start": "2026-12-06T07:30:00+00:00", "calls": 400}
    new = {"start": "2026-12-06T08:30:00+00:00", "calls": 120}
    meta = {"provider": "gemini", "run_id": "r1", "sessions": [old, new]}
    (tmp_path / "a.scores.json").write_text(json.dumps({"meta": meta, "scores": []}))
    # The same run's checkpoint is newer and wins over its partial report.
    (tmp_path / ".runs" / "r1").mkdir(parents=True)
    later = {**meta, "sessions": [old, new, {"start": "2026-12-06T09:00:00+00:00", "calls": 5}]}
    (tmp_path / ".runs" / "r1" / "spec.json").write_text(json.dumps(later))
    other = {"provider": "direct", "run_id": "r2", "sessions": [new]}
    (tmp_path / "b.scores.json").write_text(json.dumps({"meta": other, "scores": []}))
    assert replay.gemini_calls_on("2026-12-05") == 400
    assert replay.gemini_calls_on("2026-12-06") == 125

    p = CountingProvider(MockProvider(scripted=["{}"] * 5), limit=None, quota_left=1)
    asyncio.run(p.complete(Prompt("plan", "x")))
    with pytest.raises(DailyQuotaExhausted):
        asyncio.run(p.complete(Prompt("plan", "x")))


def test_verifier_rates_keep_design_tickets_apart() -> None:
    from report import VERIFIER_DESIGN_TICKETS, _feature_sections

    from app.config import Features

    seen = sorted(VERIFIER_DESIGN_TICKETS)[0]
    scores = [
        _s(ticket_id=seen, ver_reject_correct=2),
        _s(ticket_id="T-2001", ver_accept_correct=3, ver_reject_wrong=1),
    ]
    truth = {t: {"root_cause_category": "job"} for t in (seen, "T-2001")}
    text = "\n".join(_feature_sections(scores, truth, Features(verifier=True)))
    unseen_row = next(line for line in text.splitlines() if line.startswith("| Unseen"))
    design_row = next(line for line in text.splitlines() if line.startswith("| Used during"))
    assert unseen_row.split(" | ")[1:5] == ["3", "0", "0", "1"]
    assert design_row.split(" | ")[3] == "2"
    assert seen in text


def test_cassette_path_is_shown_relative_inside_the_repo_only(tmp_path: Path) -> None:
    from replay import REPO, _shown_path

    assert _shown_path(REPO / "eval" / "x.json.gz") == "eval/x.json.gz"
    assert _shown_path(tmp_path / "x.json.gz") == str((tmp_path / "x.json.gz").resolve())


def test_index_lists_ablation_comparisons(tmp_path: Path) -> None:
    import report

    (tmp_path / "ablation-20261206T000000Z-mock-dev.md").write_text("# x\n")
    report.write_index(tmp_path)
    index = (tmp_path / "INDEX.md").read_text()
    assert "## Ablation comparisons" in index
    assert "(ablation-20261206T000000Z-mock-dev.md)" in index
    assert "## Runs without a report" in index and "crashed after 25 of 60" in index


def test_memory_replay_starts_empty_each_run_and_refuses_test(tmp_path: Path) -> None:
    import os
    import subprocess

    env = {
        **os.environ,
        "EVAL_REPORTS_DIR": str(tmp_path),
        "LLM_PROVIDER": "mock",
        "MEMORY": "on",
    }
    ids = split_ids("dev")[:12]  # the first similar past fix appears at the ninth ticket
    cmd = [sys.executable, str(EVAL / "replay.py"), "--split", "dev", "--runs", "2"]
    done = subprocess.run([*cmd, "--tickets", *ids], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    (scores_file,) = tmp_path.glob("*.scores.json")
    scores = json.loads(scores_file.read_text())["scores"]
    for run in (1, 2):
        mine = [s for s in scores if s["run"] == run]
        assert mine[0]["memory_shown"] == 0  # nothing carried over from the previous run
        assert any(s["memory_shown"] for s in mine)
    (report,) = [p for p in tmp_path.glob("*.md") if p.name != "INDEX.md"]
    assert "## Memory: past fixes" in report.read_text()
    test = subprocess.run(
        [sys.executable, str(EVAL / "replay.py"), "--split", "test"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert test.returncode != 0 and "dev split only" in test.stderr


def test_auditor_eval_on_the_dev_variant() -> None:
    from auditor_eval import evaluate

    r = evaluate("dev")
    assert r["planted"] >= 8 and r["decoys"] >= 10
    assert r["recall"] == 1.0 and r["precision"] == 1.0 and not r["decoys_reported"]


def test_cross_labels_name_both_systems_and_fixes_stay_in_one() -> None:
    from app.fixes.planner import system_problems
    from app.models import ProposedFix

    labels = json.loads((REPO / "data" / "gen-phase4" / "ground_truth.json").read_text())
    truth = {t: gt for t, gt in labels["tickets"].items() if "root_system" in gt}
    assert len(truth) == 24
    roots = {gt["root_system"] for gt in truth.values()}
    assert roots == {"PLAN", "WMS", "S4-PRD"}
    assert any(gt["root_system"] != gt["symptom_system"] for gt in truth.values())
    for gt in truth.values():
        fix = ProposedFix.model_validate(
            {
                "type": gt["expected_fix_type"],
                "description": "-",
                "change_set": gt["expected_change_set"],
            }
        )
        assert system_problems(gt["root_cause_object"], fix.change_set) == []


def test_risk_dev_fixes_are_high_risk_and_need_the_typed_phrase() -> None:
    from app.deps import DependencyMap, Rules, blast_radius
    from app.landscape import Landscape
    from app.models import ProposedFix

    land = REPO / "data" / "gen-phase4" / "landscape"
    truth = json.loads((REPO / "data" / "gen-phase4" / "ground_truth.json").read_text())["tickets"]
    risk = split_ids("risk_dev")
    assert len(risk) >= 3
    for tid in risk:
        gt = truth[tid]
        assert gt["high_risk"] and "root_system" not in gt
        fix = ProposedFix.model_validate(
            {
                "type": gt["expected_fix_type"],
                "description": "-",
                "change_set": gt["expected_change_set"],
            }
        )
        br = blast_radius(
            fix.change_set, Landscape(land), DependencyMap.load(land), Rules.load(), ticket_id=tid
        )
        assert br.level == "high" and br.confirmation == f"APPROVE {tid}"
