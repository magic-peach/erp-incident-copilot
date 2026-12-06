"""Ablation: the same split under cumulative feature configs, side by side.

    python eval/ablation.py run --provider direct --split dev            # all 5 configs
    python eval/ablation.py run --provider direct --split dev --configs full --runs 3
    python eval/ablation.py run --provider mock --split dev --configs baseline hints hybrid
    python eval/ablation.py compare eval/reports/A.scores.json eval/reports/B.scores.json

``run`` calls ``replay.py`` once per config, with every feature flag set explicitly in
the environment (so nothing leaks in from the shell), then writes a comparison.
``compare`` builds the comparison from reports that already exist, for example a
Gemini run finished over several days with ``replay.py --resume``.

The comparison is a new file, eval/reports/ablation-<timestamp>-<provider>-<split>.md;
nothing is overwritten. It reports numbers and deltas only. It doesn't change any
default: which features to turn on is decided by a person reading it.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

EVAL = Path(__file__).resolve().parent
REPO = EVAL.parent
sys.path.insert(0, str(REPO / "backend"))
sys.path.insert(0, str(EVAL))

from metrics import METRICS, STAGES, Summary, by_run, summarize  # noqa: E402
from report import VERIFIER_DESIGN_TICKETS, _verifier_row  # noqa: E402
from scoring import Score  # noqa: E402

REPORTS = Path(os.environ.get("EVAL_REPORTS_DIR", REPO / "eval" / "reports"))

# Cumulative: each config adds one feature to the one before it.
CONFIGS: dict[str, dict[str, str]] = {
    "baseline": {"TOOL_HINTS": "off", "HYBRID": "off", "VOTES": "1", "VERIFIER": "off"},
    "hints": {"TOOL_HINTS": "on", "HYBRID": "off", "VOTES": "1", "VERIFIER": "off"},
    "hybrid": {"TOOL_HINTS": "on", "HYBRID": "on", "VOTES": "1", "VERIFIER": "off"},
    "voting": {"TOOL_HINTS": "on", "HYBRID": "on", "VOTES": "3", "VERIFIER": "off"},
    "full": {"TOOL_HINTS": "on", "HYBRID": "on", "VOTES": "3", "VERIFIER": "on"},
}
LABELS = {
    "baseline": "1. baseline",
    "hints": "2. + tool hints",
    "hybrid": "3. + hybrid",
    "voting": "4. + voting (N=3)",
    "full": "5. + verifier (full)",
}
ROWS = ["passed", "category", "object", "esc_precision", "esc_recall", "misleading"]
STAGE_ROWS = ["investigation", "diagnosis", "fix_valid", "fix_exact"]


def config_of(meta: dict[str, Any]) -> str:
    """The config name matching a report's recorded feature flags, or 'custom'."""
    f = meta.get("features") or {}
    flags = {
        "TOOL_HINTS": "on" if f.get("tool_hints") else "off",
        "HYBRID": "on" if f.get("hybrid") else "off",
        "VOTES": str(f.get("votes", 1)),
        "VERIFIER": "on" if f.get("verifier") else "off",
    }
    return next((name for name, c in CONFIGS.items() if c == flags), "custom")


def load(path: Path) -> tuple[dict[str, Any], list[Score]]:
    data = json.loads(path.read_text())
    return data["meta"], [Score(**s) for s in data["scores"]]


def _mean(s: Summary) -> float | None:
    return sum(s.rates) / len(s.rates) if s.rates else None


def _delta(v: float | None, base: float | None) -> str:
    if v is None or base is None:
        return ""
    d = 100 * (v - base)
    return f" ({'+' if d >= 0 else ''}{d:.0f})"


def render(entries: list[tuple[str, dict[str, Any], list[Score]] | tuple[str, None, str]]) -> str:
    """entries: (config, meta, scores) for a run, or (config, None, why) for a skipped one."""
    first = next((e for e in entries if e[1] is not None), None)
    meta0: dict[str, Any] = first[1] if first and first[1] is not None else {}
    out = [
        f"# Ablation: {meta0.get('split', '?')} split, {meta0.get('provider', '?')} / "
        f"{meta0.get('model', '?')}",
        "",
        f"Generated {datetime.now(UTC).strftime('%Y-%m-%d %H:%M')} UTC by `eval/ablation.py`. "
        "Configs are cumulative: each adds one feature to the one before. Deltas in "
        "brackets are percentage points against the baseline. Every number comes from the "
        "report linked in its column; nothing here is estimated, and no default was changed "
        "because of it.",
        "",
    ]
    if meta0.get("provider") == "mock" or any(
        e[1] is not None and (e[1].get("features") or {}).get("hybrid") for e in entries
    ):
        out += [
            "> **Rules inflate legacy scores.** The rule set was written while looking at the "
            "legacy tickets, so the mock provider and HYBRID=on are inflated on the legacy "
            "split. Judge them on dev and test only."
            + (
                " **This comparison is on the legacy split.**"
                if meta0.get("split") == "legacy"
                else ""
            ),
            "",
        ]
    if any(e[1] is not None and e[1].get("status") == "partial" for e in entries):
        out += [
            "> **Partial runs.** At least one column covers only part of the split (marked "
            "partial); its rates are over the tickets it finished, so compare it with care.",
            "",
        ]
    head = ["Metric"]
    sep = ["---"]
    summaries: list[dict[str, Summary] | None] = []
    for name, meta, scores in entries:
        if meta is None:
            head.append(f"{LABELS.get(name, name)}")
            summaries.append(None)
        else:
            assert isinstance(scores, list)
            runs = len(by_run(scores))
            partial = " partial" if meta.get("status") == "partial" else ""
            head.append(
                f"[{LABELS.get(name, name)}]({meta['_stem']}.md) ({runs} run{'s' if runs > 1 else ''}{partial})"
            )
            table = {**METRICS, **STAGES}
            summaries.append({s.name: s for s in summarize(scores, table)})
        sep.append("---")
    out += ["| " + " | ".join(head) + " |", "|" + "|".join(sep) + "|"]
    base = next((s for s in summaries if s is not None), None)
    for key in ROWS + STAGE_ROWS:
        label = (base or {}).get(key)
        cells = [label.label if label else key]
        for s, (_name, _meta, why) in zip(summaries, entries, strict=True):
            if s is None:
                cells.append(f"N/A ({why})")
                continue
            here = s[key]
            delta = "" if s is base else _delta(_mean(here), _mean(base[key]) if base else None)
            cells.append(here.cell() + delta)
        out.append("| " + " | ".join(cells) + " |")
    # cost rows
    cost_cells = ["Model calls per ticket (mean)"]
    tok_cells = ["Tokens per ticket (mean)"]
    sec_cells = ["Seconds per ticket (mean)"]
    usd_cells = ["Cost per ticket (USD, mean)"]
    for _name, meta, scores in entries:
        if meta is None:
            cost_cells.append("N/A")
            tok_cells.append("N/A")
            sec_cells.append("N/A")
            usd_cells.append("N/A")
            continue
        assert isinstance(scores, list)
        answered = [s for s in scores if s.provider_error is None] or scores
        n = max(len(answered), 1)
        cost_cells.append(f"{sum(s.llm_calls for s in answered) / n:.1f}")
        tok_cells.append(f"{sum(s.prompt_tokens + s.completion_tokens for s in answered) / n:.0f}")
        sec_cells.append(f"{sum(s.seconds for s in answered) / n:.1f}")
        usd = [s.cost_usd for s in answered]
        usd_cells.append(
            f"{sum(u for u in usd if u is not None) / n:.4f}"
            if all(u is not None for u in usd)
            else "unknown (not priced)"
        )
    out += ["| " + " | ".join(c) + " |" for c in (cost_cells, tok_cells, sec_cells, usd_cells)]
    with_verifier = [
        (name, meta, scores)
        for name, meta, scores in entries
        if meta is not None and (meta.get("features") or {}).get("verifier")
    ]
    if with_verifier:
        out += [
            "",
            "## Verifier",
            "",
            "Reviews of dry-run-valid fixes, scored against the labels. Verifier v2 was designed "
            "by reading the fixes v1 reviewed on dev tickets "
            f"{', '.join(sorted(VERIFIER_DESIGN_TICKETS))}; only the **unseen** rows measure "
            "it.",
            "",
            "| Run | Tickets | Accepted correct | Accepted wrong (missed) | Rejected correct "
            "(false rejection) | Rejected wrong (caught) | Catch rate | False-rejection rate |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for name, meta, scores in with_verifier:
            assert isinstance(scores, list) and meta is not None
            run = f"{LABELS.get(name, name)}, `{meta['commit']}`"
            unseen = [s for s in scores if s.ticket_id not in VERIFIER_DESIGN_TICKETS]
            design = [s for s in scores if s.ticket_id in VERIFIER_DESIGN_TICKETS]
            out.append(f"| {run} " + _verifier_row("Unseen", unseen))
            if design:
                out.append(f"| {run} " + _verifier_row("Used during design", design))
    out += ["", "## Runs", ""]
    for name, meta, scores in entries:
        if meta is None:
            out.append(f"- {LABELS.get(name, name)}: not run ({scores})")
            continue
        sessions = meta.get("sessions") or []
        loads = [
            "/".join(str(x) for x in (s.get("machine") or {}).get("load", [])) for s in sessions
        ]
        seen = [(s.get("machine") or {}).get("ollama_models") for s in sessions]
        models = sorted({m for ms in seen for m in (ms or [])})
        out.append(
            f"- {LABELS.get(name, name)}: `{meta['_stem']}`, commit `{meta['commit']}`, "
            f"{len(sessions)} session(s), load {', '.join(loads) or '?'}; "
            f"Ollama loaded: {', '.join(models) or ('unknown' if None in seen else 'none')}"
        )
    out.append("")
    return "\n".join(out)


def write(text: str, provider: str, split: str) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    stem, n = f"ablation-{stamp}-{provider}-{split}", 1
    path = REPORTS / f"{stem}.md"
    while path.exists():
        n += 1
        path = REPORTS / f"{stem}-{n}.md"
    path.write_text(text)
    return path


def _entry(name: str, path: Path) -> tuple[str, dict[str, Any], list[Score]]:
    meta, scores = load(path)
    meta["_stem"] = path.name.removesuffix(".scores.json")
    return name, meta, scores


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="run replay.py once per config, then compare")
    run.add_argument("--provider", default="mock")
    run.add_argument("--split", default="dev", choices=["dev", "legacy", "test"])
    run.add_argument("--configs", nargs="*", default=list(CONFIGS), choices=list(CONFIGS))
    run.add_argument("--runs", type=int, default=1)
    run.add_argument("--note", default="")
    run.add_argument("replay_args", nargs=argparse.REMAINDER, help="after --: passed to replay")
    cmp = sub.add_parser("compare", help="compare existing *.scores.json reports")
    cmp.add_argument("reports", nargs="+", type=Path)
    args = parser.parse_args()

    entries: list[Any] = []
    if args.cmd == "compare":
        for p in args.reports:
            name, meta, scores = _entry("", p)
            entries.append((config_of(meta), meta, scores))
        provider, split = entries[0][1]["provider"], entries[0][1]["split"]
    else:
        provider, split = args.provider, args.split
        extra = [a for a in args.replay_args if a != "--"]
        for name in args.configs:
            if provider == "mock" and CONFIGS[name]["HYBRID"] == "on":
                # The mock *is* the rule set, so offering it rule candidates measures nothing.
                entries.append((name, None, "the mock provider is the rule set itself"))
                continue
            env = {**os.environ, **CONFIGS[name], "PYTHONUNBUFFERED": "1"}
            cmd = [
                sys.executable,
                str(EVAL / "replay.py"),
                "--split",
                split,
                "--provider",
                provider,
                "--runs",
                str(args.runs),
                "--note",
                f"ablation {name}" + (f"; {args.note}" if args.note else ""),
                *extra,
            ]
            print(f"== {LABELS[name]}: {' '.join(cmd[1:])}", flush=True)
            proc = subprocess.run(cmd, env=env, stdout=subprocess.PIPE, text=True, check=False)
            sys.stdout.write(proc.stdout)
            m = re.search(r"^Report: (.+)\.md$", proc.stdout, re.M)
            if m is None:
                entries.append((name, None, f"replay exited {proc.returncode} without a report"))
                continue
            entries.append(_entry(name, Path(m[1] + ".scores.json")))
            if proc.returncode == 3:
                print(f"   {name} stopped early; its column is partial.", flush=True)
    path = write(render(entries), provider, split)
    print(f"Ablation: {path}")


if __name__ == "__main__":
    main()
