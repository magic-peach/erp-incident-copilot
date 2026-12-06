"""Score one investigation against its labels, stage by stage.

Only eval/ reads the label files. The stages, in pipeline order:

1. Investigation: did the tools collect the labelled object's record (``evidence_ok``),
   and what share of the labelled key evidence (``key_found`` / ``key_total``)?
2. Diagnosis: is the draft's category and object right (``draft_object_ok``), before
   the confidence threshold or the fix step can change the outcome?
3. Fix validity: did any fix attempt pass the dry run, and on which attempt?
4. Fix correctness: does the final change set equal the labelled one (``fix_exact``),
   or at least make the same kind of change to the same row (``fix_same_target``)?

The headline ``passed`` keeps phase 1's definition (right category, object and fix
type, or a correct escalation) so results stay comparable with earlier reports.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from app.agent.reasoner import normalize_object
from app.agent.tools import ToolBox
from app.fixes.planner import op_table
from app.fixes.suggest import canonical
from app.landscape import parse_object_key, system_of
from app.models import Investigation, ProposedFix


@dataclass
class Score:
    """How one run of one ticket compares with its labels."""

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
    misleading: bool = False
    # stage 1: investigation
    evidence_ok: bool | None = None
    key_found: int = 0
    key_total: int = 0
    # stage 2: diagnosis before the threshold and the fix step
    draft_made: bool = False
    draft_escalated: bool = False
    draft_confidence: float | None = None
    draft_category_ok: bool = False
    draft_object_ok: bool | None = None
    # stage 3: fix validity
    fix_attempts: int = 0
    fix_valid_attempt: int | None = None
    matched_suggestion: str | None = None
    suggestions_offered: int = 0
    # stage 4: fix correctness
    fix_type_ok: bool = False
    fix_exact: bool | None = None
    fix_same_target: bool | None = None
    # citations
    cited: int = 0
    cited_existing: int = 0
    cited_relevant: int = 0
    relevance_counted: bool = False
    # cost
    tool_calls: int = 0
    llm_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    tokens_estimated: bool = False
    cost_usd: float | None = 0.0
    seconds: float = 0.0
    rejections: list[str] = field(default_factory=list)
    provider_error: str | None = None
    # features
    hybrid_path: str | None = None
    vote_agreement: float | None = None
    # VERIFIER: its verdicts on dry-run-valid fixes, scored against the labels here in eval/.
    ver_reject_correct: int = 0  # false rejection: it rejected a correct fix
    ver_reject_wrong: int = 0  # catch: it rejected a wrong fix
    ver_accept_correct: int = 0
    ver_accept_wrong: int = 0  # miss: it accepted a wrong fix
    # MEMORY: past fixes shown to the reasoner, and whether the diagnosis cited one.
    memory_shown: int = 0
    memory_negatives: int = 0
    memory_cited: bool = False
    # Cross-system tickets: the systems the final fix changes.
    fix_systems: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def _memory_fields(inv: Investigation) -> dict[str, Any]:
    shown = [r for t in inv.tool_results if t.tool == "similar_fixes" for r in t.records]
    return {
        "memory_shown": len(shown),
        "memory_negatives": sum(bool(r.data.get("rolled_back")) for r in shown),
        "memory_cited": any(c.id.startswith("memory:") for c in inv.diagnosis.evidence),
    }


def relevant(text: str, gt_object: str | None) -> bool:
    """A cited record is relevant if it names the labelled table or one of its key values."""
    if not gt_object:
        return False
    table, key = parse_object_key(gt_object)
    tokens = [table] + [v for v in key.values() if len(v) >= 3]
    low = text.lower()
    return any(t.lower() in low for t in tokens)


# --------------------------------------------------------------------------- rejection kinds

_REJECTION_KINDS: list[tuple[str, re.Pattern[str]]] = [
    ("verifier rejected the fix", re.compile(r"^\s*verifier:", re.I)),
    ("vote merge", re.compile(r"^vote merge", re.I)),
    ("invalid JSON", re.compile(r"not valid JSON", re.I)),
    (
        "reply does not match the schema",
        re.compile(r"not a valid (diagnosis|fix)|validation error", re.I),
    ),
    (
        "number outside the lists",
        re.compile(
            r"is not in the (evidence|candidate objects) list|is not a number like"
            r"|cited, but the evidence list is empty",
            re.I,
        ),
    ),
    ("invented evidence ID", re.compile(r"never returned by a tool", re.I)),
    (
        "uncited sentence",
        re.compile(r"sentence without a citation|evidence is empty", re.I),
    ),
    (
        "object not in the records",
        re.compile(r"root_cause_object .* is not the object|root_cause_object is missing", re.I),
    ),
    ("dry run: read-only table", re.compile(r"read-only", re.I)),
    (
        "dry run: unknown table or field",
        re.compile(r"unknown (table|field|role|object)|has no field", re.I),
    ),
    (
        "dry run: row exists / missing",
        re.compile(r"already exists|does not exist|no row", re.I),
    ),
    (
        "dry run: old value mismatch",
        re.compile(r"old value|current value|\} \w+ is .+, not ", re.I),
    ),
    ("dry run: key fields", re.compile(r"key", re.I)),
    ("unparseable plan", re.compile(r"^plan round", re.I)),
]


def rejection_kind(error: str) -> str:
    """Classify a validation error message into a short, stable kind."""
    stage = (
        "fix"
        if error.startswith("fix attempt")
        else "plan"
        if error.startswith("plan")
        else "diagnose"
    )
    body = error.split(":", 1)[1] if ":" in error and stage != "plan" else error
    for kind, pattern in _REJECTION_KINDS:
        if pattern.search(body):
            return f"{stage}: {kind}"
    return f"{stage}: other"


def provider_error_kind(error: str) -> str:
    """429 / 400 / timeout / other, from a provider error message."""
    low = error.lower()
    if "429" in low or "rate limit" in low or "rate_limit" in low or "too many requests" in low:
        return "rate limited (429)"
    if "timeout" in low or "timed out" in low:
        return "timeout"
    if "400" in low or "bad request" in low or "tool_use_failed" in low:
        return "bad request (400)"
    if re.search(r"\b5\d\d\b", low):
        return "server error (5xx)"
    if "budget" in low:
        return "budget exhausted"
    return "other"


# --------------------------------------------------------------------------- score


def _fix_match(fix: ProposedFix | None, gt: dict[str, Any]) -> tuple[bool | None, bool | None]:
    """(exact change set, same op kind on the same row) against the labelled change set."""
    expected = gt.get("expected_change_set")
    if expected is None or gt["should_escalate"]:
        return None, None
    if fix is None:
        return False, False
    want = ProposedFix.model_validate(
        {"type": gt["expected_fix_type"], "description": "-", "change_set": expected}
    )
    exact = canonical(fix.change_set) == canonical(want.change_set)
    target = normalize_object(gt["root_cause_object"] or "")

    def _target(op: Any) -> str:
        data = op.model_dump()
        if data["op"] == "add_auth_value":
            return normalize_object(
                f"AGR_1251/AGR_NAME={data['role']},FIELD={data['field']},OBJECT={data['object']}"
            )
        key = ",".join(f"{k}={v}" for k, v in sorted(data.get("key", {}).items()))
        return normalize_object(f"{data['table']}/{key}")

    same = any(op.op == gt["expected_fix_type"] and _target(op) == target for op in fix.change_set)
    return exact, same


def correct_change(change_set: list[dict[str, Any]] | None, gt: dict[str, Any]) -> bool:
    """Is this change set the labelled kind of change on the labelled row?"""
    if not change_set or gt["should_escalate"] or not gt["root_cause_object"]:
        return False
    try:
        fix = ProposedFix.model_validate(
            {
                "type": gt["expected_fix_type"],
                "description": "-",
                "change_set": change_set,
            }
        )
    except ValueError:
        return False
    if gt.get("expected_change_set") is not None:
        exact, same = _fix_match(fix, gt)
        return bool(exact or same)
    target = normalize_object(gt["root_cause_object"])
    for op in fix.change_set:
        data = op.model_dump()
        if data["op"] != gt["expected_fix_type"]:
            continue
        if data["op"] == "add_auth_value":
            obj = f"AGR_1251/AGR_NAME={data['role']},FIELD={data['field']},OBJECT={data['object']}"
        else:
            obj = f"{data['table']}/" + ",".join(
                f"{k}={v}" for k, v in sorted(data.get("key", {}).items())
            )
        if normalize_object(obj) == target:
            return True
    return False


def score(
    inv: Investigation,
    gt: dict[str, Any],
    tools: ToolBox,
    run: int,
    seconds: float,
    prices: dict[str, Any] | None = None,
) -> Score:
    d = inv.diagnosis
    should = bool(gt["should_escalate"])
    gt_obj = gt["root_cause_object"]
    category_ok = d.root_cause_category == gt["root_cause_category"]
    object_ok: bool | None = None
    if not should:
        object_ok = bool(d.root_cause_object) and normalize_object(
            d.root_cause_object or ""
        ) == normalize_object(gt_obj)
    fix_types = set()
    if d.proposed_fix is not None:
        fix_types = {d.proposed_fix.type} | {op.op for op in d.proposed_fix.change_set}
    fix_type_ok = gt["expected_fix_type"] in fix_types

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
        reason = f"object {d.root_cause_object}, expected {gt_obj}"
    elif not fix_type_ok:
        passed, kind = False, "wrong fix type"
        reason = f"fix {sorted(fix_types)}, expected {gt['expected_fix_type']}"
    else:
        passed, kind, reason = True, "", "correct cause, object and fix type"

    # Stage 1: what the investigation collected.
    collected = {r.id for t in inv.tool_results for r in t.records}
    collected_objects = {
        normalize_object(i.partition(":")[2].removesuffix("#absent")) for i in collected
    }
    evidence_ok = None if should else normalize_object(gt_obj) in collected_objects
    key = list(gt.get("key_evidence") or [])

    # Stage 2: the draft diagnosis, before the threshold and the fix step.
    draft = inv.draft
    draft_object_ok: bool | None = None
    if draft is not None and not should:
        draft_object_ok = (
            not draft.escalate
            and draft.root_cause_category == gt["root_cause_category"]
            and normalize_object(draft.root_cause_object or "") == normalize_object(gt_obj)
        )

    # Stage 3 and 4: fix.
    valid = [a.attempt for a in inv.fix_attempts if a.ok]
    matched = next((a.matched_suggestion for a in inv.fix_attempts if a.ok), None)
    exact, same = _fix_match(d.proposed_fix, gt)

    cited_ids = list(dict.fromkeys(c.id for c in d.evidence))
    resolved = {i: tools.resolve(i) for i in cited_ids}
    existing = [r for r in resolved.values() if r is not None]
    rel = [r for r in existing if relevant(f"{r.id} {r.text}", gt_obj)]

    verdicts = {
        "reject_correct": 0,
        "reject_wrong": 0,
        "accept_correct": 0,
        "accept_wrong": 0,
    }
    for a in inv.fix_attempts:
        if a.verifier is None:
            continue
        right = correct_change(a.change_set, gt)
        verb = "accept" if a.verifier.get("verdict") == "accept" else "reject"
        verdicts[f"{verb}_{'correct' if right else 'wrong'}"] += 1

    calls = inv.llm_calls
    cost: float | None = 0.0
    for c in calls:
        if c.cost_usd is not None:
            cost = None if cost is None else cost + c.cost_usd
        elif prices is not None and c.model in prices:
            p = prices[c.model]
            cost = None if cost is None else cost + p.cost(c.prompt_tokens, c.completion_tokens)
        else:
            cost = None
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
        misleading=bool(gt.get("misleading_symptom")),
        evidence_ok=evidence_ok,
        key_found=sum(1 for k in key if k in collected),
        key_total=len(key),
        draft_made=draft is not None,
        draft_escalated=bool(draft and draft.escalate),
        draft_confidence=draft.confidence if draft else None,
        draft_category_ok=bool(draft and draft.root_cause_category == gt["root_cause_category"]),
        draft_object_ok=draft_object_ok,
        fix_attempts=len(inv.fix_attempts),
        fix_valid_attempt=valid[0] if valid else None,
        matched_suggestion=matched,
        suggestions_offered=len(inv.fix_suggestions),
        fix_type_ok=fix_type_ok,
        fix_exact=exact,
        fix_same_target=same,
        cited=len(cited_ids),
        cited_existing=len(existing),
        cited_relevant=len(rel),
        relevance_counted=not should,
        tool_calls=len(inv.tool_results),
        llm_calls=len(calls),
        prompt_tokens=sum(c.prompt_tokens for c in calls),
        completion_tokens=sum(c.completion_tokens for c in calls),
        tokens_estimated=any(c.tokens_estimated for c in calls),
        cost_usd=cost,
        seconds=seconds,
        rejections=[rejection_kind(e) for e in inv.validation_errors],
        hybrid_path=(inv.hybrid or {}).get("path"),
        **_memory_fields(inv),
        fix_systems=sorted(
            {
                system_of(op_table(op))
                for op in (d.proposed_fix.change_set if d.proposed_fix else [])
            }
        ),
        vote_agreement=inv.vote_agreement,
        ver_reject_correct=verdicts["reject_correct"],
        ver_reject_wrong=verdicts["reject_wrong"],
        ver_accept_correct=verdicts["accept_correct"],
        ver_accept_wrong=verdicts["accept_wrong"],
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
        misleading=bool(gt.get("misleading_symptom")),
        cost_usd=None,
        provider_error=provider_error_kind(error),
    )
