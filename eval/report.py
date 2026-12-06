"""Render a replay report and the index of every report."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from metrics import METRICS, STAGES, Summary, by_run, ece, flips, summarize
from scoring import Score

from app.agent.prompts import EXAMPLE_TICKETS
from app.config import Features
from app.models import Investigation

if TYPE_CHECKING:
    from replay import RunSpec

# Runs that started but wrote no report, so they appear nowhere else in the index.
UNREPORTED_RUNS = [
    (
        "2026-12-06",
        "`82b7f8a`",
        "router / llama3.1:8b",
        "test",
        "crashed after 25 of 60 tickets: the model passed a string where get_master_data "
        "expects an object, and the tool dispatcher let the error through (fixed in "
        "`2f9bfd5`). No report or scores were written. Not rerun: llama3.1:8b is retired, "
        "and the test split is run once, later, with the approved defaults.",
    ),
]

PHASE1_REPORTS = [
    ("report.md", "legacy", "mock", "rules-v1", "phase 1 pipeline (one call)"),
    (
        "report-router-ollama.md",
        "legacy",
        "router",
        "llama3.1:8b",
        "phase 1 pipeline (one call)",
    ),
    (
        "report-router-groq.md",
        "legacy",
        "router",
        "openai/gpt-oss-120b",
        "phase 1, partial record",
    ),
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
    scores: list[Score],
    invs: list[Investigation],
    spec: RunSpec,
    model: str,
    truth: dict[str, Any],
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
        f"| Runs | {spec.runs} "
        + (
            "(not seeded: Gemini's OpenAI-compatible endpoint has no seed parameter) |"
            if spec.provider == "gemini"
            else f"(seeds {spec.seed} to {spec.seed + spec.runs - 1}) |"
        ),
    ]
    features = Features(**spec.features) if spec.features else Features()
    out.append(f"| Features | {_feature_text(features)} |")
    out.append(f"| Ollama num_ctx | {spec.num_ctx or 'not recorded'} |")
    if spec.cassette:
        out.append(f"| Cassette | `{spec.cassette}` |")
    if spec.max_calls:
        out.append(f"| Call budget | {spec.max_calls} |")
    total = n_tickets * spec.runs
    if spec.status == "partial":
        out.append(
            f"| Status | **partial: {len(scores)} of {total} ticket runs** "
            f"(resume with `--resume {spec.run_id}`) |"
        )
    for i, sess in enumerate(spec.sessions, start=1):
        m = sess.get("machine") or {}
        load = "/".join(str(x) for x in m.get("load", [])) or "?"
        loaded = m.get("ollama_models")
        ctx = m.get("ollama_context") or {}
        models = (
            "unknown"
            if loaded is None
            else ", ".join(f"{x} (context {ctx[x]})" if x in ctx else x for x in loaded)
            or "none loaded"
        )
        stop = f"; stopped: {sess['stopped']}" if sess.get("stopped") else ""
        out.append(
            f"| Session {i} | {sess.get('start', '?')} to {sess.get('end', '?')} UTC, "
            f"{sess.get('tickets', 0)} ticket runs, {sess.get('calls', '?')} model calls; "
            f"load {load}; Ollama: {models}{stop} |"
        )
    days = sorted({str(x.get("start", ""))[:10] for x in spec.sessions if x.get("start")})
    if len(days) > 1:
        out.append(f"| Spread over | {len(days)} days ({', '.join(days)}) |")
    if spec.note:
        out.append(f"| Note | {spec.note} |")
    out += ["", "All data is synthetic. Numbers below come from this run only.", ""]
    if spec.provider == "mock" or features.hybrid:
        out += [
            "> **Rules inflate legacy scores.** The rule set in `heuristics.py` was written while "
            "looking at the legacy tickets, so any score that uses it (the mock provider, or "
            "HYBRID=on) is inflated on the legacy split. Judge it on dev and test only."
            + (" **This report is on the legacy split.**" if spec.split == "legacy" else ""),
            "",
        ]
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

    out += _feature_sections(scores, truth, features)
    out += _cross_section(scores, truth)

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
        sized = [c for c in calls if c.num_ctx]
        if sized:
            tight = [c for c in sized if c.context_tight]
            out.append(
                f"- Context check: {len(tight)} of {len(sized)} Ollama calls had prompt + max "
                f"answer tokens above num_ctx (largest prompt "
                f"{max(c.prompt_tokens for c in sized)} tokens, num_ctx "
                f"{', '.join(str(n) for n in sorted({c.num_ctx for c in sized if c.num_ctx}))})"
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
        out += [
            "",
            "`eval/threshold.py` sweeps the escalation threshold over dev-split reports.",
        ]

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
    out += [
        "",
        "## Runs without a report",
        "",
        "| Date (UTC) | Commit | Provider / model | Split | What happened |",
        "|---|---|---|---|---|",
        *[f"| {d} | {c} | {m} | {sp} | {w} |" for d, c, m, sp, w in UNREPORTED_RUNS],
    ]
    comparisons = sorted(reports.glob("ablation-*.md"))
    if comparisons:
        out += [
            "",
            "## Ablation comparisons",
            "",
            "Written by `eval/ablation.py` from the runs above; each links the runs it compares.",
            "",
            *[f"- [{c.stem}]({c.name})" for c in comparisons],
        ]
    audits = sorted(
        ((json.loads(p.read_text()), p) for p in reports.glob("*.auditor.json")),
        key=lambda dp: (dp[0]["meta"]["started"], dp[1].name),
    )
    if audits:
        out += [
            "",
            "## Config auditor",
            "",
            "Written by `eval/auditor_eval.py` on seeded landscape variants (no model).",
            "",
            "| Report | Date (UTC) | Commit | Variant | Recall | Precision | Near misses reported |",
            "|---|---|---|---|---|---|---|",
        ]
        for data, path in audits:
            meta, r = data["meta"], data["result"]
            stem = path.name.removesuffix(".auditor.json")
            out.append(
                f"| [{stem}]({stem}.md) | {meta['started'][:16].replace('T', ' ')} "
                f"| `{meta['commit']}` | {r['split']} | {_rate(r['true_positives'], r['planted'])} "
                f"| {_rate(r['true_positives'], r['new_findings'])} "
                f"| {len(r['decoys_reported'])} of {r['decoys']} |"
            )
    (reports / "INDEX.md").write_text("\n".join(out) + "\n")


def _feature_text(f: Features) -> str:
    return (
        f"tool hints {'on' if f.tool_hints else 'off'}, hybrid {'on' if f.hybrid else 'off'}, "
        f"votes {f.votes}"
        + (
            f" (temperature {f.vote_temperature}, discount {f.vote_discount})"
            if f.votes > 1
            else ""
        )
        + f", verifier {'on' if f.verifier else 'off'}"
    )


def _rate(n: int, d: int) -> str:
    return f"{100 * n / d:.0f}% ({n}/{d})" if d else "n/a"


def _feature_sections(scores: list[Score], truth: dict[str, Any], f: Features) -> list[str]:
    out: list[str] = []
    if f.hybrid:
        paths: dict[str, Counter[str]] = defaultdict(Counter)
        for s in scores:
            if s.hybrid_path:
                paths[truth[s.ticket_id]["root_cause_category"]][s.hybrid_path] += 1
        names = ["kept", "edited", "own", "escalated"]
        out += [
            "",
            "## Hybrid: which path won",
            "",
            "Per labelled category: the model kept a rule candidate, edited one, gave its own "
            "answer, or escalated. Tickets where no rule fired have no path.",
            "",
            "| Category | " + " | ".join(names) + " | Passed when kept | Passed when own |",
            "|---|" + "---|" * (len(names) + 2),
        ]
        for cat in sorted(paths):
            row = [str(paths[cat][n]) for n in names]
            kept = [
                s
                for s in scores
                if s.hybrid_path == "kept" and truth[s.ticket_id]["root_cause_category"] == cat
            ]
            own = [
                s
                for s in scores
                if s.hybrid_path == "own" and truth[s.ticket_id]["root_cause_category"] == cat
            ]
            out.append(
                f"| {cat} | "
                + " | ".join(row)
                + f" | {_rate(sum(s.passed for s in kept), len(kept))} "
                f"| {_rate(sum(s.passed for s in own), len(own))} |"
            )
    if f.votes > 1:
        levels: dict[float, list[Score]] = defaultdict(list)
        for s in scores:
            if s.vote_agreement is not None:
                levels[round(s.vote_agreement, 2)].append(s)
        out += [
            "",
            "## Voting: accuracy by agreement level",
            "",
            "| Agreement | Tickets | Passed | Draft right (fixable) |",
            "|---|---|---|---|",
        ]
        for level in sorted(levels, reverse=True):
            ss = levels[level]
            fix = [s for s in ss if not s.should_escalate]
            out.append(
                f"| {level:.2f} | {len(ss)} | {_rate(sum(s.passed for s in ss), len(ss))} "
                f"| {_rate(sum(bool(s.draft_object_ok) for s in fix), len(fix))} |"
            )
        out.append("")
        out.append("Below a strict majority the ticket is escalated with the competing hypotheses.")
    if f.verifier:
        unseen = [s for s in scores if s.ticket_id not in VERIFIER_DESIGN_TICKETS]
        design = [s for s in scores if s.ticket_id in VERIFIER_DESIGN_TICKETS]
        out += [
            "",
            "## Verifier",
            "",
            "Each dry-run-valid fix the verifier reviewed, scored against the labels (correct = "
            "the labelled kind of change on the labelled row). Verifier v2 was designed by "
            "reading the 15 fixes verifier v1 reviewed on dev tickets "
            f"{', '.join(sorted(VERIFIER_DESIGN_TICKETS))}. Only the **unseen** rows measure "
            "it; the design rows are shown apart and are not evidence that it works.",
            "",
            "| Tickets | Accepted correct | Accepted wrong (missed) | Rejected correct "
            "(false rejection) | Rejected wrong (caught) | Catch rate | False-rejection rate |",
            "|---|---|---|---|---|---|---|",
            _verifier_row("Unseen", unseen),
        ]
        if design:
            out.append(_verifier_row("Used during design", design))
    if f.memory:
        shown = [s for s in scores if s.memory_shown]
        unshown = [s for s in scores if not s.memory_shown]
        neg = [s for s in scores if s.memory_negatives]
        cited = [s for s in scores if s.memory_cited]
        out += [
            "",
            "## Memory: past fixes",
            "",
            "Each run starts with an empty memory. After every ticket a simulated approver "
            "(eval/oracle_approver.py, reading the dev labels) approves a fix that scored as "
            "correct and records a wrong one as approved then rolled back (a negative example). "
            "Early tickets in a run see few past fixes, so the per-ticket rows below are not "
            "a controlled comparison: compare against the same config with MEMORY off.",
            "",
            "| Tickets | Ticket runs | Passed |",
            "|---|---|---|",
            f"| A past fix was shown | {len(shown)} | {_rate(sum(s.passed for s in shown), len(shown))} |",
            f"| None was shown | {len(unshown)} | "
            f"{_rate(sum(s.passed for s in unshown), len(unshown))} |",
            f"| A rolled-back fix was shown | {len(neg)} | "
            f"{_rate(sum(s.passed for s in neg), len(neg))} |",
            f"| The diagnosis cited a past fix | {len(cited)} | "
            f"{_rate(sum(s.passed for s in cited), len(cited))} |",
        ]
    return out


def _cross_section(scores: list[Score], truth: dict[str, Any]) -> list[str]:
    """Cross-system tickets (their labels name a symptom and a root-cause system)."""
    cross = [s for s in scores if "root_system" in truth[s.ticket_id]]
    if not cross:
        return []
    out = [
        "",
        "## Cross-system tickets",
        "",
        "Reported in one system, caused in another (or in the same one). A separate category: "
        "these tickets have their own landscape with the connected systems PLAN and WMS. A "
        "fix may change only the root-cause system; the fix step rejects one that does not.",
        "",
        "| Root-cause system | Symptom system | Ticket runs | Passed | Fix proposed | "
        "Fix only in the root-cause system |",
        "|---|---|---|---|---|---|",
    ]
    groups: dict[tuple[str, str], list[Score]] = defaultdict(list)
    for s in cross:
        gt = truth[s.ticket_id]
        groups[(gt["root_system"], gt["symptom_system"])].append(s)
    for (root, symptom), ss in sorted(groups.items()):
        fixed = [s for s in ss if s.fix_systems]
        only = [s for s in fixed if s.fix_systems == [root]]
        out.append(
            f"| {root} | {symptom} | {len(ss)} | {_rate(sum(s.passed for s in ss), len(ss))} "
            f"| {_rate(len(fixed), len(ss))} | {_rate(len(only), len(fixed))} |"
        )
    return out


# Dev tickets whose fixes were read to design verifier v2 (the 15 fixes verifier v1 reviewed
# in run 20261206T041938Z-418285a-gemini-dev-hints+hybrid+votes3+verifier). The verifier's
# rates on these tickets are reported apart from the rest.
VERIFIER_DESIGN_TICKETS = frozenset(
    {
        "T-2004",
        "T-2005",
        "T-2009",
        "T-2014",
        "T-2017",
        "T-2018",
        "T-2019",
        "T-2022",
        "T-2032",
        "T-2037",
        "T-2039",
    }
)


def _verifier_row(label: str, scores: list[Score]) -> str:
    rc = sum(s.ver_reject_correct for s in scores)
    rw = sum(s.ver_reject_wrong for s in scores)
    ac = sum(s.ver_accept_correct for s in scores)
    aw = sum(s.ver_accept_wrong for s in scores)
    return f"| {label} | {ac} | {aw} | {rc} | {rw} | {_rate(rw, rw + aw)} | {_rate(rc, rc + ac)} |"
