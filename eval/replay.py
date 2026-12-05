"""Replay every ticket through the agent and score it against the ground truth.

This is the only code that reads data/ground_truth.json. The agent runs on the
pristine landscape in data/ (read-only), so a replay never changes anything.

    python eval/replay.py --provider mock --runs 1
    python eval/replay.py --provider router --runs 3 --out eval/report-router.md
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import subprocess
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "backend"))

from app.agent.investigator import Investigator  # noqa: E402
from app.agent.providers import ProviderError, make_provider  # noqa: E402
from app.agent.reasoner import normalize_object  # noqa: E402
from app.agent.tools import ToolBox  # noqa: E402
from app.config import load_settings  # noqa: E402
from app.landscape import parse_object_key  # noqa: E402
from app.main import load_tickets  # noqa: E402
from app.models import Investigation  # noqa: E402

BUCKETS = [(0.0, 0.4), (0.4, 0.6), (0.6, 0.8), (0.8, 1.01)]


@dataclass
class Score:
    """How one run of one ticket compares with the ground truth."""

    ticket_id: str
    run: int
    passed: bool
    reason: str
    failure_kind: str
    category_ok: bool
    object_ok: bool | None
    escalated: bool
    should_escalate: bool
    confidence: float
    cited: int
    cited_existing: int
    cited_relevant: int
    relevance_counted: bool
    tool_calls: int
    seconds: float


def _relevant(text: str, gt_object: str | None) -> bool:
    """A cited record is relevant if it names the ground-truth table or one of its key values."""
    if not gt_object:
        return False
    table, key = parse_object_key(gt_object)
    tokens = [table] + [v for v in key.values() if len(v) >= 3]
    low = text.lower()
    return any(t.lower() in low for t in tokens)


def score(
    inv: Investigation, gt: dict[str, Any], tools: ToolBox, run: int, seconds: float
) -> Score:
    d = inv.diagnosis
    should = bool(gt["should_escalate"])
    category_ok = d.root_cause_category == gt["root_cause_category"]
    object_ok: bool | None = None
    if not should:
        object_ok = bool(d.root_cause_object) and normalize_object(
            d.root_cause_object or ""
        ) == normalize_object(gt["root_cause_object"])
    fix_types = set()
    if d.proposed_fix is not None:
        fix_types = {d.proposed_fix.type} | {op.op for op in d.proposed_fix.change_set}
    fix_ok = gt["expected_fix_type"] in fix_types

    if should:
        passed = d.escalate
        reason, kind = (
            ("escalated as expected", "")
            if passed
            else (
                f"proposed a fix ({d.root_cause_object}) instead of escalating",
                "missed escalation",
            )
        )
    elif d.escalate:
        passed, kind = False, "unneeded escalation"
        why = (d.escalation_reason or "").splitlines()[0][:90]
        reason = f"escalated instead of fixing: {why}"
    elif not category_ok:
        passed, kind = False, "wrong category"
        reason = f"category {d.root_cause_category}, expected {gt['root_cause_category']} ({d.root_cause_object})"
    elif not object_ok:
        passed, kind = False, "wrong object"
        reason = f"object {d.root_cause_object}, expected {gt['root_cause_object']}"
    elif not fix_ok:
        passed, kind = False, "wrong fix type"
        reason = f"fix {sorted(fix_types)}, expected {gt['expected_fix_type']}"
    else:
        passed, kind, reason = True, "", "correct cause, object and fix type"

    cited_ids = list(dict.fromkeys(c.id for c in d.evidence))
    resolved = {i: tools.resolve(i) for i in cited_ids}
    existing = [r for r in resolved.values() if r is not None]
    relevant = [r for r in existing if _relevant(f"{r.id} {r.text}", gt["root_cause_object"])]
    return Score(
        ticket_id=inv.ticket_id,
        run=run,
        passed=passed,
        reason=reason,
        failure_kind=kind,
        category_ok=category_ok,
        object_ok=object_ok,
        escalated=d.escalate,
        should_escalate=should,
        confidence=d.confidence,
        cited=len(cited_ids),
        cited_existing=len(existing),
        cited_relevant=len(relevant),
        relevance_counted=not should,
        tool_calls=len(inv.tool_results),
        seconds=seconds,
    )


def provider_failure(ticket_id: str, gt: dict[str, Any], run: int, error: str) -> Score:
    """A ticket whose investigation was aborted by a provider error counts as a failure."""
    return Score(
        ticket_id=ticket_id,
        run=run,
        passed=False,
        reason=f"provider error: {error[:90]}",
        failure_kind="provider error",
        category_ok=False,
        object_ok=None if gt["should_escalate"] else False,
        escalated=False,
        should_escalate=bool(gt["should_escalate"]),
        confidence=0.0,
        cited=0,
        cited_existing=0,
        cited_relevant=0,
        relevance_counted=False,
        tool_calls=0,
        seconds=0.0,
    )


async def replay(
    provider_name: str,
    runs: int,
    only: set[str] | None = None,
    dump: Path | None = None,
) -> tuple[list[Score], list[Investigation], str]:
    settings = replace(load_settings(), llm_provider=provider_name)
    tickets = {k: v for k, v in load_tickets(settings.tickets_dir).items() if not only or k in only}
    truth = json.loads((settings.data_dir / "ground_truth.json").read_text())["tickets"]
    tools = ToolBox(settings.landscape_source)
    scores: list[Score] = []
    investigations: list[Investigation] = []
    provider = make_provider(settings)
    async with provider:
        for run in range(1, runs + 1):
            for ticket in tickets.values():
                start = time.perf_counter()
                try:
                    inv = await Investigator(tools, provider).investigate(ticket)
                except ProviderError as exc:
                    s = provider_failure(ticket.id, truth[ticket.id], run, str(exc))
                    scores.append(s)
                    print(f"run {run} {ticket.id} FAIL {s.reason}", flush=True)
                    continue
                elapsed = time.perf_counter() - start
                investigations.append(inv)
                if dump:
                    with dump.open("a") as f:
                        f.write(json.dumps({"run": run, **inv.model_dump()}) + "\n")
                s = score(inv, truth[ticket.id], tools, run, elapsed)
                scores.append(s)
                mark = "PASS" if s.passed else "FAIL"
                print(f"run {run} {ticket.id} {mark} {s.reason}", flush=True)
    return scores, investigations, provider.name


def _pct(n: int, d: int) -> str:
    return f"{100 * n / d:.0f}% ({n}/{d})" if d else "n/a"


def _quantile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    idx = max(0, min(len(ordered) - 1, round(q * (len(ordered) - 1))))
    return ordered[idx]


def render(
    scores: list[Score],
    invs: list[Investigation],
    provider: str,
    runs: int,
    truth: dict[str, Any],
) -> str:
    n = len(scores)
    fixable = [s for s in scores if not s.should_escalate]
    passed = sum(s.passed for s in scores)
    tp = sum(s.escalated and s.should_escalate for s in scores)
    fp = sum(s.escalated and not s.should_escalate for s in scores)
    fn = sum(not s.escalated and s.should_escalate for s in scores)
    cited = sum(s.cited for s in scores)
    existing = sum(s.cited_existing for s in scores)
    rel_scores = [s for s in scores if s.relevance_counted]
    rel_existing = sum(s.cited_existing for s in rel_scores)
    relevant = sum(s.cited_relevant for s in rel_scores)
    calls = [c for inv in invs for c in inv.llm_calls]
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=REPO,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        sha = "unknown"

    out = [
        "# Replay evaluation report",
        "",
        f"Generated {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')} by `eval/replay.py` "
        f"at commit `{sha}`. Provider: **{provider}**, runs: **{runs}**, tickets per run: "
        f"**{n // runs}**. All data is synthetic.",
        "",
    ]
    if provider == "mock":
        out += [
            "> The mock provider is a hand-written rule set (`backend/app/agent/heuristics.py`) by the "
            "same author as the dataset. It sees only the ticket and tool results, never the ground "
            "truth, but its score shows that the pipeline works end to end. It is **not** a measure of "
            "how well a language model does.",
            "",
        ]
    out += [
        "## Headline",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Tickets passed (cause, object, fix type, or correct escalation) | {_pct(passed, n)} |",
        f"| Root-cause category accuracy | {_pct(sum(s.category_ok for s in scores), n)} |",
        f"| Exact root-cause object accuracy (fixable tickets) | "
        f"{_pct(sum(bool(s.object_ok) for s in fixable), len(fixable))} |",
        f"| Escalation precision | {_pct(tp, tp + fp)} |",
        f"| Escalation recall | {_pct(tp, tp + fn)} |",
        f"| Cited evidence IDs that exist | {_pct(existing, cited)} |",
        f"| Cited evidence that is relevant (fixable tickets) | {_pct(relevant, rel_existing)} |",
        f"| Mean tool calls per ticket | {statistics.mean(s.tool_calls for s in scores):.1f} |",
        f"| Tickets lost to provider errors (counted as failures) | "
        f"{sum(s.failure_kind == 'provider error' for s in scores)}/{len(scores)} |",
        "",
        "Relevant means the cited record names the ground-truth table or one of its key values. "
        "Citation existence is checked by looking every ID up again in the landscape, independently "
        "of the agent.",
        "",
        "## Confidence vs. accuracy",
        "",
        "| Confidence | Tickets | Passed | Accuracy |",
        "|---|---|---|---|",
    ]
    for lo, hi in BUCKETS:
        bucket = [s for s in scores if lo <= s.confidence < hi]
        label = f"{lo:.1f} to {min(hi, 1.0):.1f}"
        acc = _pct(sum(s.passed for s in bucket), len(bucket)) if bucket else "n/a"
        out.append(f"| {label} | {len(bucket)} | {sum(s.passed for s in bucket)} | {acc} |")
    out += [
        "",
        "Tickets below 0.6 are always escalated, so a pass there means a correct escalation.",
        "",
    ]

    out += [
        "## Per ticket",
        "",
        "| Ticket | Category (expected) | Misleading symptom | Result | Reason |",
        "|---|---|---|---|---|",
    ]
    by_ticket: dict[str, list[Score]] = defaultdict(list)
    for s in scores:
        by_ticket[s.ticket_id].append(s)
    for tid, ss in by_ticket.items():
        gt = truth[tid]
        ok = sum(s.passed for s in ss)
        result = ("pass" if ok == len(ss) else "fail") if runs == 1 else f"{ok}/{len(ss)} pass"
        reasons = "; ".join(sorted({s.reason for s in ss if not s.passed})) or ss[0].reason
        out.append(
            f"| {tid} | {gt['root_cause_category']} | {'yes' if gt['misleading_symptom'] else ''} "
            f"| {result} | {reasons} |"
        )

    out += ["", "## Where it fails", ""]
    failures = [s for s in scores if not s.passed]
    if not failures:
        out.append("No failures in this run.")
    for kind, count in Counter(s.failure_kind for s in failures).most_common():
        tids = sorted({s.ticket_id for s in failures if s.failure_kind == kind})
        misleading = [t for t in tids if truth[t]["misleading_symptom"]]
        out.append(
            f"- **{kind}** ({count}): {', '.join(tids)}"
            + (f" (misleading symptom: {', '.join(misleading)})" if misleading else "")
        )
    out.append("")

    out += ["## Model calls", ""]
    if not calls:
        out.append("No model calls were recorded.")
    else:
        latencies = [c.latency_ms for c in calls]
        out += [
            f"- Calls: {len(calls)} ({len(calls) / max(len(invs), 1):.1f} per investigated ticket)",
            f"- Latency p50 / p95: {_quantile(latencies, 0.5):.0f} ms / {_quantile(latencies, 0.95):.0f} ms",
            f"- Failovers (router): {sum(c.failovers for c in calls)}",
            f"- Cache hits (router): {sum(c.cached for c in calls)}",
            "",
            "| Provider | Backend | Model | Calls |",
            "|---|---|---|---|",
        ]
        for (p, b, m), k in Counter((c.provider, c.backend, c.model) for c in calls).most_common():
            out.append(f"| {p} | {b} | {m} | {k} |")
        rejected = sum(1 for inv in invs for e in inv.validation_errors if e.startswith("attempt"))
        out += ["", f"Diagnoses rejected by validation (then retried): {rejected}"]
    out.append("")
    return "\n".join(out)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--provider", default="mock", choices=["mock", "router", "direct"])
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--out", type=Path, default=REPO / "eval" / "report.md")
    parser.add_argument("--tickets", nargs="*", help="only these ticket IDs (default: all)")
    parser.add_argument("--dump", type=Path, help="append every investigation as JSON lines here")
    args = parser.parse_args()
    if args.dump and args.dump.exists():
        args.dump.unlink()
    scores, invs, provider = asyncio.run(
        replay(args.provider, args.runs, set(args.tickets or []), args.dump)
    )
    truth = json.loads((REPO / "data" / "ground_truth.json").read_text())["tickets"]
    args.out.write_text(render(scores, invs, provider, args.runs, truth))
    passed = sum(s.passed for s in scores)
    print(f"\n{passed}/{len(scores)} passed. Report written to {args.out}")


if __name__ == "__main__":
    main()
