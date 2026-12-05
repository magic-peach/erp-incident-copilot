"""Aggregate scores: per-run rates, mean and min-max across runs, calibration, flips."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from scoring import Score

Ratio = tuple[int, int]


def _ratio(
    scores: Iterable[Score], keep: Callable[[Score], bool], ok: Callable[[Score], bool]
) -> Ratio:
    pool = [s for s in scores if keep(s)]
    return sum(ok(s) for s in pool), len(pool)


def _fixable(s: Score) -> bool:
    return not s.should_escalate


def _answered(s: Score) -> bool:
    return s.provider_error is None


# name -> (description, function of one run's scores)
METRICS: dict[str, tuple[str, Callable[[list[Score]], Ratio]]] = {
    "passed": (
        "Tickets passed (cause, object, fix type, or correct escalation)",
        lambda ss: _ratio(ss, lambda s: True, lambda s: s.passed),
    ),
    "category": (
        "Root-cause category accuracy",
        lambda ss: _ratio(ss, lambda s: True, lambda s: s.category_ok),
    ),
    "object": (
        "Exact root-cause object accuracy (fixable tickets)",
        lambda ss: _ratio(ss, _fixable, lambda s: bool(s.object_ok)),
    ),
    "esc_precision": (
        "Escalation precision",
        lambda ss: _ratio(ss, lambda s: s.escalated, lambda s: s.should_escalate),
    ),
    "esc_recall": (
        "Escalation recall",
        lambda ss: _ratio(ss, lambda s: s.should_escalate, lambda s: s.escalated),
    ),
    "misleading": (
        "Passed, tickets with a misleading symptom",
        lambda ss: _ratio(ss, lambda s: s.misleading, lambda s: s.passed),
    ),
    "straight": (
        "Passed, tickets without a misleading symptom",
        lambda ss: _ratio(ss, lambda s: not s.misleading, lambda s: s.passed),
    ),
    "cited_exist": (
        "Cited evidence IDs that exist",
        lambda ss: (sum(s.cited_existing for s in ss), sum(s.cited for s in ss)),
    ),
    "cited_relevant": (
        "Cited evidence that is relevant (fixable tickets)",
        lambda ss: (
            sum(s.cited_relevant for s in ss if s.relevance_counted),
            sum(s.cited_existing for s in ss if s.relevance_counted),
        ),
    ),
}

STAGES: dict[str, tuple[str, Callable[[list[Score]], Ratio]]] = {
    "investigation": (
        "1. Investigation found the labelled object's record (fixable, answered)",
        lambda ss: _ratio(
            ss, lambda s: _fixable(s) and _answered(s), lambda s: bool(s.evidence_ok)
        ),
    ),
    "key_evidence": (
        "1. Labelled key evidence collected (records)",
        lambda ss: (sum(s.key_found for s in ss), sum(s.key_total for s in ss if _answered(s))),
    ),
    "diagnosis_given_evidence": (
        "2. Draft diagnosis right, given the evidence was found",
        lambda ss: _ratio(
            ss, lambda s: _fixable(s) and bool(s.evidence_ok), lambda s: bool(s.draft_object_ok)
        ),
    ),
    "diagnosis": (
        "2. Draft diagnosis right (fixable, answered)",
        lambda ss: _ratio(
            ss, lambda s: _fixable(s) and _answered(s), lambda s: bool(s.draft_object_ok)
        ),
    ),
    "fix_valid": (
        "3. Fix passed the dry run (drafts that proposed a fix)",
        lambda ss: _ratio(
            ss,
            lambda s: s.draft_made and not s.draft_escalated,
            lambda s: s.fix_valid_attempt is not None,
        ),
    ),
    "fix_first_try": (
        "3. ... on the first attempt",
        lambda ss: _ratio(
            ss, lambda s: s.draft_made and not s.draft_escalated, lambda s: s.fix_valid_attempt == 1
        ),
    ),
    "fix_exact": (
        "4. Fix equals the labelled change set (right diagnosis, valid fix)",
        lambda ss: _ratio(
            ss,
            lambda s: (
                bool(s.draft_object_ok)
                and s.fix_valid_attempt is not None
                and s.fix_exact is not None
            ),
            lambda s: bool(s.fix_exact),
        ),
    ),
    "fix_target": (
        "4. Fix makes the labelled kind of change to the labelled row",
        lambda ss: _ratio(
            ss,
            lambda s: (
                bool(s.draft_object_ok)
                and s.fix_valid_attempt is not None
                and s.fix_same_target is not None
            ),
            lambda s: bool(s.fix_same_target),
        ),
    ),
    "used_suggestion": (
        "Valid fixes that matched a landscape suggestion",
        lambda ss: _ratio(
            ss,
            lambda s: s.fix_valid_attempt is not None,
            lambda s: s.matched_suggestion is not None,
        ),
    ),
}


@dataclass
class Summary:
    """One metric across runs."""

    name: str
    label: str
    per_run: list[Ratio]

    @property
    def rates(self) -> list[float]:
        return [n / d for n, d in self.per_run if d]

    def cell(self) -> str:
        if not self.rates:
            return "n/a"
        if len(self.per_run) == 1:
            n, d = self.per_run[0]
            return f"{100 * n / d:.0f}% ({n}/{d})"
        mean = sum(self.rates) / len(self.rates)
        lo, hi = min(self.rates), max(self.rates)
        counts = ", ".join(f"{n}/{d}" for n, d in self.per_run)
        return f"{100 * mean:.0f}% (min {100 * lo:.0f}%, max {100 * hi:.0f}%; {counts})"


def by_run(scores: list[Score]) -> dict[int, list[Score]]:
    runs: dict[int, list[Score]] = defaultdict(list)
    for s in scores:
        runs[s.run].append(s)
    return dict(sorted(runs.items()))


def summarize(
    scores: list[Score], table: dict[str, tuple[str, Callable[[list[Score]], Ratio]]]
) -> list[Summary]:
    runs = by_run(scores)
    return [
        Summary(name, label, [fn(ss) for ss in runs.values()])
        for name, (label, fn) in table.items()
    ]


def ece(
    scores: list[Score], bins: int = 10
) -> tuple[float | None, list[tuple[float, float, int, float, float]]]:
    """Expected calibration error of the draft confidence on fixable tickets.

    "Correct" means the draft named the right category and object. Returns the ECE and
    the bins as (low, high, count, mean confidence, accuracy).
    """
    pts = [
        (s.draft_confidence, bool(s.draft_object_ok))
        for s in scores
        if not s.should_escalate and s.draft_confidence is not None and not s.draft_escalated
    ]
    if not pts:
        return None, []
    rows = []
    total = 0.0
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        inside = [(c, ok) for c, ok in pts if lo <= c < hi or (b == bins - 1 and c == 1.0)]
        if not inside:
            continue
        conf = sum(c for c, _ in inside) / len(inside)
        acc = sum(ok for _, ok in inside) / len(inside)
        total += len(inside) / len(pts) * abs(conf - acc)
        rows.append((lo, hi, len(inside), conf, acc))
    return total, rows


def flips(scores: list[Score]) -> dict[str, tuple[int, int]]:
    """Ticket -> (passes, runs), for every ticket."""
    out: dict[str, list[bool]] = defaultdict(list)
    for s in scores:
        out[s.ticket_id].append(s.passed)
    return {t: (sum(v), len(v)) for t, v in out.items()}
