"""Render a replay report and the index of every report."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from metrics import METRICS, STAGES, Summary, by_run, ece, flips, summarize
from scoring import Score

from app.agent.prompts import EXAMPLE_TICKETS
from app.models import Investigation

if TYPE_CHECKING:
    from replay import RunSpec

PHASE1_REPORTS = [
    ("report.md", "legacy", "mock", "rules-v1", "phase 1 pipeline (one call)"),
    ("report-router-ollama.md", "legacy", "router", "llama3.1:8b", "phase 1 pipeline (one call)"),
    ("report-router-groq.md", "legacy", "router", "openai/gpt-oss-120b", "phase 1, partial record"),
]


def _quantile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    return ordered[max(0, min(len(ordered) - 1, round(q * (len(ordered) - 1))))]


def _table(rows: list[Summary]) -> list[str]:
    out = ["| Metric | Value |", "|---|---|"]
    out += [f"| {r.label} | {r.cell()} |" for r in rows]
    return out


def _money(v: float) -> str:
    return f"${v:.4f}" if v < 1 else f"${v:.2f}"


def render(
    scores: list[Score], invs: list[Investigation], spec: RunSpec, model: str, truth: dict[str, Any]
) -> str:
    n_tickets = len(spec.tickets)
    mode = f"oracle evidence ({spec.decoys} decoys)" if spec.oracle else "full investigation"
    out = [
        f"# Replay report: {spec.split} split, {spec.provider} / {model}",
        "",
        "| | |",
        "|---|---|",
        f"| Date (UTC) | {spec.started.strftime('%Y-%m-%d %H:%M')} |",
        f"| Commit | `{spec.commit}` |",
        f"| Provider / model | {spec.provider} / {model} |",
        f"| Split | {spec.split} ({n_tickets} tickets) |",
        f"| Mode | {mode} |",
        f"| Runs | {spec.runs} (seeds {spec.seed} to {spec.seed + spec.runs - 1}) |",
    ]
    if spec.cassette:
        out.append(f"| Cassette | `{spec.cassette}` |")
    if spec.note:
        out.append(f"| Note | {spec.note} |")
    out += ["", "All data is synthetic. Numbers below come from this run only.", ""]
    if spec.oracle:
        out += [
            "> **Oracle evidence (eval only).** The investigation step was skipped: the model was "
            "handed the labelled records plus unrelated decoy rows. This measures diagnosis and fix "
            "on their own; it is not how the product runs.",
            "",
        ]
    if spec.provider == "mock":
        out += [
            "> The mock provider is a hand-written rule set (`backend/app/agent/heuristics.py`), "
            "written against the legacy tickets. It never sees labels. Its score shows the pipeline "
            "works end to end; it is **not** a measure of a language model.",
            "",
        ]

    out += ["## Headline", ""]
    if spec.runs > 1:
        out += [
            "Mean over runs, with the min and max of the per-run rates and each run's counts.",
            "",
        ]
    out += _table(summarize(scores, METRICS))
    errors = [s for s in scores if s.provider_error]
    seen = [t for t in spec.tickets if t in EXAMPLE_TICKETS]
    if seen:
        rest = [s for s in scores if s.ticket_id not in EXAMPLE_TICKETS]
        label = f"Passed, excluding the {len(seen)} prompt-example tickets"
        out += [
            f"| {label} | {Summary('x', label, [(sum(s.passed for s in ss), len(ss)) for ss in by_run(rest).values()]).cell()} |"
        ]
    out += [
        f"| Tickets lost to provider errors (counted as failures) | {len(errors)}/{len(scores)} |",
        "",
        "Relevant means the cited record names the labelled table or one of its key values. "
        "Every cited ID is looked up again in the landscape, independently of the agent.",
        "",
        "## Stages",
        "",
        "Where a ticket is lost, in pipeline order. *Draft* is the diagnosis before the confidence "
        "threshold and the fix step. Rows that need labels the legacy set doesn't have (key "
        "evidence, expected change sets) show n/a there.",
        "",
    ]
    out += _table(summarize(scores, STAGES))
    attempts = Counter(s.fix_valid_attempt for s in scores if s.fix_valid_attempt)
    if attempts:
        out += [
            "",
            "Valid fixes by attempt: "
            + ", ".join(f"attempt {a}: {k}" for a, k in sorted(attempts.items())),
        ]

    # ------------------------------------------------------------------ cost
    calls = [c for inv in invs for c in inv.llm_calls]
    answered = [s for s in scores if s.provider_error is None]
    out += ["", "## Tokens and cost", ""]
    if not calls:
        out.append("No model calls were recorded.")
    else:
        per_ticket = [s.prompt_tokens + s.completion_tokens for s in answered]
        known = [s.cost_usd for s in answered if s.cost_usd is not None]
        estimated = any(c.tokens_estimated for c in calls)
        out += [
            f"- Model calls: {len(calls)} ({len(calls) / max(len(answered), 1):.1f} per answered ticket)",
            f"- Tokens per ticket: mean {sum(per_ticket) / max(len(per_ticket), 1):.0f} "
            f"(prompt {sum(s.prompt_tokens for s in answered) / max(len(answered), 1):.0f}, "
            f"completion {sum(s.completion_tokens for s in answered) / max(len(answered), 1):.0f}), "
            f"max {max(per_ticket, default=0)}"
            + (" (some counts **estimated** at 4 characters per token)" if estimated else ""),
        ]
        if len(known) == len(answered) and known:
            out.append(
                f"- Cost per ticket: mean {_money(sum(known) / len(known))}, "
                f"total {_money(sum(known))} (`config/pricing.toml`, or the router's own figure)"
            )
        else:
            out.append(
                f"- Cost: unknown for {len(answered) - len(known)} of {len(answered)} tickets "
                "(model not in `config/pricing.toml`); not estimated."
            )
        latencies = [c.latency_ms for c in calls]
        out += [
            f"- Latency per call p50 / p95: {_quantile(latencies, 0.5):.0f} ms / {_quantile(latencies, 0.95):.0f} ms",
            f"- Router failovers: {sum(c.failovers for c in calls)}; cache hits: {sum(c.cached for c in calls)}",
            "",
            "| Purpose | Provider | Backend | Model | Calls | Mean prompt tokens |",
            "|---|---|---|---|---|---|",
        ]
        groups: dict[tuple[str, str, str, str], list[int]] = defaultdict(list)
        for c in calls:
            groups[(c.purpose.split("#")[0], c.provider, c.backend, c.model)].append(
                c.prompt_tokens
            )
        for (purpose, p, b, m), toks in sorted(groups.items()):
            out.append(
                f"| {purpose} | {p} | {b} | {m} | {len(toks)} | {sum(toks) / len(toks):.0f} |"
            )

    # ------------------------------------------------------------------ calibration
    value, bins = ece(scores)
    out += ["", "## Calibration", ""]
    if value is None:
        out.append("No draft diagnoses with a confidence to calibrate.")
    else:
        out += [
            f"Expected calibration error of the draft confidence: **{value:.3f}** "
            "(fixable tickets with a non-escalated draft; correct = right category and object; "
            "10 equal-width bins).",
            "",
            "| Confidence | Drafts | Mean confidence | Accuracy |",
            "|---|---|---|---|",
        ]
        out += [f"| {lo:.1f} to {hi:.1f} | {k} | {c:.2f} | {a:.0%} |" for lo, hi, k, c, a in bins]
        out += ["", "`eval/threshold.py` sweeps the escalation threshold over dev-split reports."]

    # ------------------------------------------------------------------ failures
    out += ["", "## Failures", ""]
    fails = [s for s in scores if not s.passed]
    if not fails:
        out.append("No failures.")
    for kind, count in Counter(s.failure_kind for s in fails).most_common():
        tids = sorted({s.ticket_id for s in fails if s.failure_kind == kind})
        mis = [t for t in tids if truth[t].get("misleading_symptom")]
        out.append(
            f"- **{kind}** ({count}): {', '.join(tids)}"
            + (f" (misleading symptom: {', '.join(mis)})" if mis else "")
        )
    rejections = Counter(r for s in scores for r in s.rejections)
    out += ["", "Validation rejections (each was fed back and retried):", ""]
    if rejections:
        out += ["| Rejection | Count |", "|---|---|"]
        out += [f"| {k} | {n} |" for k, n in rejections.most_common()]
    else:
        out.append("None.")
    perr = Counter(s.provider_error for s in errors)
    out += ["", "Provider errors (kept apart from model mistakes):", ""]
    out += [f"- {k}: {n}" for k, n in perr.most_common()] or ["None."]

    # ------------------------------------------------------------------ per ticket
    pass_counts = flips(scores)
    flipping = sorted(t for t, (p, n) in pass_counts.items() if 0 < p < n)
    out += ["", "## Per ticket", ""]
    if spec.runs > 1:
        out += [
            f"Tickets whose result changed between runs ({len(flipping)}): "
            + (", ".join(flipping) if flipping else "none"),
            "",
        ]
    out += [
        "| Ticket | Category | Misleading | Template | Passes | Reasons for failing |",
        "|---|---|---|---|---|---|",
    ]
    by_ticket: dict[str, list[Score]] = defaultdict(list)
    for s in scores:
        by_ticket[s.ticket_id].append(s)
    for tid in spec.tickets:
        ss = by_ticket.get(tid, [])
        gt = truth[tid]
        p, n = pass_counts.get(tid, (0, 0))
        reasons = "; ".join(sorted({s.reason for s in ss if not s.passed}))
        out.append(
            f"| {tid}{' (prompt example)' if tid in EXAMPLE_TICKETS else ''} | {gt['root_cause_category']} | {'yes' if gt.get('misleading_symptom') else ''} "
            f"| {gt.get('template', '')} | {p}/{n} | {reasons} |"
        )
    out.append("")
    return "\n".join(out)


def write_index(reports: Path) -> None:
    """Rebuild reports/INDEX.md from every *.scores.json; reports themselves are never touched."""
    rows = []
    loaded = [(json.loads(p.read_text()), p) for p in reports.glob("*.scores.json")]
    for data, path in sorted(loaded, key=lambda dp: (dp[0]["meta"]["started"], dp[1].name)):
        meta, scores = data["meta"], [Score(**s) for s in data["scores"]]
        runs = by_run(scores)
        passed = summarize(scores, {"passed": METRICS["passed"]})[0]
        mode = "oracle" if meta.get("oracle") else "full"
        rows.append(
            f"| [{path.name.removesuffix('.scores.json')}]({path.name.removesuffix('.scores.json')}.md) "
            f"| {meta['started'][:16].replace('T', ' ')} | `{meta['commit']}` | {meta['provider']} "
            f"| {meta['model']} | {meta['split']} | {mode} | {len(runs)} | {passed.cell()} "
            f"| {sum(s.provider_error is not None for s in scores)} | {meta.get('note', '')} |"
        )
    out = [
        "# Eval reports",
        "",
        "Every replay run, newest last. Generated by `eval/replay.py`; reports are never "
        "overwritten. Pass rate is the mean over runs (min, max; per-run counts).",
        "",
        "| Report | Date (UTC) | Commit | Provider | Model | Split | Mode | Runs | Passed | Provider errors | Note |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
        *rows,
        "",
        "## Phase 1 reports",
        "",
        "Written by the phase 1 replay (one diagnosis call, no numbered lists, legacy set only).",
        "",
        "| Report | Split | Provider | Model | Note |",
        "|---|---|---|---|---|",
    ]
    out += [f"| [{f}](../{f}) | {s} | {p} | {m} | {n} |" for f, s, p, m, n in PHASE1_REPORTS]
    (reports / "INDEX.md").write_text("\n".join(out) + "\n")
