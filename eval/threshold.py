"""Sweep the escalation threshold over saved dev-split runs. Reports only.

    python eval/threshold.py                         # every dev report
    python eval/threshold.py --model llama3.1_8b     # one model's dev reports

For each threshold t, a ticket's outcome is recomputed from its saved scores: the
agent proposes the fix if the draft diagnosis wasn't escalated, a fix passed the dry
run, and the draft confidence is at least t; otherwise it escalates. Only dev-split
runs are used, so the threshold is never tuned on the held-out test split. This
script does not change the default (CONFIDENCE_THRESHOLD in reasoner.py).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from scoring import Score

REPORTS = Path(__file__).resolve().parent / "reports"
STEPS = [round(0.05 * i, 2) for i in range(0, 20)]


def outcome(s: Score, t: float) -> bool:
    """Would this ticket pass if the threshold were ``t``?"""
    if s.provider_error is not None:
        return False
    escalate = (
        not s.draft_made
        or s.draft_escalated
        or s.fix_valid_attempt is None
        or (s.draft_confidence or 0.0) < t
    )
    if s.should_escalate:
        return escalate
    return not escalate and bool(s.draft_object_ok) and s.fix_type_ok


def sweep(scores: list[Score]) -> list[tuple[float, int, int, int, int]]:
    """(threshold, passed, wrong fixes proposed, needless escalations, total)."""
    rows = []
    for t in STEPS:
        passed = wrong = needless = 0
        for s in scores:
            ok = outcome(s, t)
            passed += ok
            escalate = s.provider_error is not None or not (
                s.draft_made
                and not s.draft_escalated
                and s.fix_valid_attempt is not None
                and (s.draft_confidence or 0.0) >= t
            )
            if not escalate and not ok:
                wrong += 1
            if escalate and not s.should_escalate and bool(s.draft_object_ok) and s.fix_type_ok:
                needless += 1
        rows.append((t, passed, wrong, needless, len(scores)))
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--model", help="only reports whose model name contains this")
    parser.add_argument("--reports", type=Path, default=REPORTS)
    args = parser.parse_args()
    groups: dict[str, list[Score]] = {}
    for path in sorted(args.reports.glob("*.scores.json")):
        data = json.loads(path.read_text())
        meta = data["meta"]
        if meta["split"] != "dev" or meta.get("oracle"):
            continue
        if args.model and args.model not in meta["model"]:
            continue
        key = f"{meta['provider']} / {meta['model']}"
        groups.setdefault(key, []).extend(Score(**s) for s in data["scores"])
    if not groups:
        raise SystemExit("no dev-split reports found")
    for key, scores in groups.items():
        print(f"\n## {key} ({len(scores)} ticket runs, dev split)\n")
        print("| Threshold | Passed | Wrong fix proposed | Right fix escalated |")
        print("|---|---|---|---|")
        for t, passed, wrong, needless, n in sweep(scores):
            mark = " (default)" if t == 0.6 else ""
            print(
                f"| {t:.2f}{mark} | {passed}/{n} ({100 * passed / n:.0f}%) | {wrong} | {needless} |"
            )


if __name__ == "__main__":
    main()
