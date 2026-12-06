"""Two model calls per ticket: diagnose, then write the fix. Validation is enforced on both.

**Call 1, diagnose.** The model sees numbered evidence (E1..En) and numbered
candidate objects (O1..Om) and answers with numbers. ``refs.References`` maps them
back to exact IDs, then the diagnosis is rejected (and retried with the problems
fed back, up to ``diagnose_attempts`` times) when:

- the reply isn't valid JSON for the schema, or uses a number that isn't in a list;
- a cited evidence ID was never returned by a tool (invented evidence);
- a sentence of ``root_cause`` has no citation (for a non-escalated diagnosis);
- ``root_cause_object`` isn't the object of any returned record.

**Call 2, fix.** Only if the model didn't escalate. It gets the target table's
schema, the current row, related rows, change history and deterministic
suggestions, and returns a change set. The change set is dry-run against the
landscape; failures are fed back verbatim, up to ``fix_attempts`` times.

Failing either step escalates with the validation errors in the handover note.
A confidence below the threshold also escalates. None of these checks is
relaxed by the numbering or the suggestions: they only make it easier to pass.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from app.agent.evidence_rank import DEFAULT_TOP_K, SEVERE, rank_evidence
from app.agent.prompts import (
    DIAGNOSE_HYBRID_SCHEMA,
    DIAGNOSE_SCHEMA,
    FIX_SCHEMA,
    VERIFY_SCHEMA,
    diagnose_prompt,
    fix_prompt,
    parse_json_object,
    verify_prompt,
)
from app.agent.providers import Completion, Prompt, Provider
from app.agent.refs import References, evidence_object
from app.config import Features
from app.fixes.context import FixContext
from app.fixes.planner import system_problems
from app.fixes.suggest import Suggestion, canonical
from app.landscape import TableSchema
from app.memory import is_memory
from app.models import (
    ChangeOp,
    Diagnosis,
    DiagnosisDraft,
    EvidenceRecord,
    FixAttempt,
    LLMCall,
    ProposedFix,
    RowDiff,
    Ticket,
    ToolResult,
)

CONFIDENCE_THRESHOLD = 0.6
DIAGNOSE_ATTEMPTS = 2
FIX_ATTEMPTS = 3
_CITATION = re.compile(r"\[([^\[\]]+)\]")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")

ChangeSetChecker = Callable[[list[ChangeOp]], list[str]]
SchemaLookup = Callable[[str], TableSchema | None]
FixContextBuilder = Callable[[str], FixContext]
SuggestionSource = Callable[[str], list[Suggestion]]
CandidateSource = Callable[[Ticket, list[EvidenceRecord]], list[dict[str, Any]]]
DiffPreview = Callable[[list[ChangeOp]], list[RowDiff]]

__all__ = ["CONFIDENCE_THRESHOLD", "Reasoner", "ReasonerResult", "evidence_object"]


def normalize_object(obj: str) -> str:
    """Case- and order-insensitive form of ``TABLE/K=V,...`` for comparisons."""
    table, _, rest = obj.strip().partition("/")
    pairs = sorted(p.strip().upper() for p in rest.split(",") if p.strip())
    return f"{table.strip().upper()}/{','.join(pairs)}"


def check_citations(d: DiagnosisDraft, pool: dict[str, EvidenceRecord]) -> list[str]:
    """Problems with the diagnosis' citations; empty if it passes."""
    problems: list[str] = []
    cited = [c.id for c in d.evidence] + _CITATION.findall(d.root_cause)
    invented = sorted({i for i in cited if i not in pool})
    if invented:
        problems.append(f"these evidence IDs were never returned by a tool: {', '.join(invented)}")
    if d.escalate:
        return problems
    if not d.evidence:
        problems.append("evidence is empty")
    masked = _CITATION.sub("[cite]", d.root_cause)
    for sentence in _SENTENCE_END.split(masked.strip()):
        if sentence and "[cite]" not in sentence:
            problems.append(f"sentence without a citation: {sentence[:120]!r}")
    # A past fix (memory:FIX-...) can support a sentence, never carry it alone.
    for sentence in _SENTENCE_END.split(d.root_cause.strip()):
        ids = _CITATION.findall(sentence)
        if ids and all(is_memory(i) for i in ids):
            problems.append(
                "this sentence cites only past fixes; also cite current evidence: "
                f"{_CITATION.sub('', sentence)[:120]!r}"
            )
    if d.evidence and all(is_memory(c.id) for c in d.evidence):
        problems.append("evidence lists only past fixes; list the current records too")
    if d.root_cause_object:
        objects = {normalize_object(o) for i in pool if (o := evidence_object(i))}
        if normalize_object(d.root_cause_object) not in objects:
            problems.append(
                f"root_cause_object {d.root_cause_object!r} is not the object of any returned "
                "record. Choose root_cause_object_index from the candidate objects list."
            )
    else:
        problems.append("root_cause_object is missing: set root_cause_object_index")
    return problems


def handover_summary(d: DiagnosisDraft, results: list[ToolResult], reason: str) -> str:
    """A note for the human L2 consultant who takes over an escalated ticket."""
    checked = (
        ", ".join(
            f"{r.tool}({', '.join(f'{k}={v}' for k, v in r.args.items() if v)})" for r in results
        )
        or "nothing"
    )
    lines = [reason.strip(), f"Checked: {checked}."]
    if d.root_cause_category != "unknown" and d.root_cause_object:
        lines.append(
            f"Working hypothesis ({d.confidence:.2f}): {d.root_cause_category} issue on "
            f"{d.root_cause_object}. {d.root_cause}"
        )
    if d.evidence:
        lines.append("Key evidence: " + ", ".join(c.id for c in d.evidence[:5]) + ".")
    return "\n".join(lines)


def _record(purpose: str, c: Completion) -> LLMCall:
    return LLMCall(
        purpose=purpose,
        provider=c.provider,
        backend=c.backend,
        model=c.model,
        latency_ms=c.latency_ms,
        failovers=c.failovers,
        cached=c.cached,
        prompt_tokens=c.prompt_tokens,
        completion_tokens=c.completion_tokens,
        tokens_estimated=c.tokens_estimated,
        cost_usd=c.cost_usd,
        num_ctx=c.num_ctx,
        context_tight=c.context_tight,
    )


@dataclass
class ReasonerResult:
    """What the calls produced, plus everything the eval needs to score each stage."""

    diagnosis: Diagnosis
    calls: list[LLMCall] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    draft: DiagnosisDraft | None = None
    fix_attempts: list[FixAttempt] = field(default_factory=list)
    suggestions: list[Suggestion] = field(default_factory=list)
    hybrid: dict[str, Any] | None = None
    votes: list[dict[str, Any]] = field(default_factory=list)
    vote_agreement: float | None = None
    verifier_notes: list[str] = field(default_factory=list)


@dataclass
class ReasonerTools:
    """Read-only access to the landscape that the diagnosis and fix steps need."""

    check_change_set: ChangeSetChecker
    schema_for: SchemaLookup
    fix_context: FixContextBuilder
    suggest: SuggestionSource
    writable: list[str]
    # HYBRID=on: rule candidates for (ticket, records). VERIFIER=on: the dry-run diff.
    candidates: CandidateSource | None = None
    preview: DiffPreview | None = None


@dataclass
class _Sample:
    """One validated (or failed) diagnosis sample, with its hybrid bookkeeping."""

    draft: DiagnosisDraft | None
    hybrid: dict[str, Any] | None = None


class Reasoner:
    """Gets a validated ``Diagnosis`` (with its fix) for one ticket from the provider.

    Optional features (``Features``), each of which can only add checks:

    - ``hybrid``: rule candidates are shown with the evidence; the model confirms or rejects
      each and gives its own answer, which is validated like any other.
    - ``votes`` > 1: the diagnosis is sampled N times; a majority (category, object) is
      needed, otherwise the ticket escalates. Less than unanimous agreement lowers confidence.
    - ``verifier``: after a fix passes the dry run, a review call checks that the change
      explains every cited error; it can reject (one more fix attempt) but never approve.
    """

    def __init__(
        self,
        provider: Provider,
        tools: ReasonerTools,
        *,
        threshold: float = CONFIDENCE_THRESHOLD,
        diagnose_attempts: int = DIAGNOSE_ATTEMPTS,
        fix_attempts: int = FIX_ATTEMPTS,
        top_k: int = DEFAULT_TOP_K,
        features: Features | None = None,
    ) -> None:
        self.provider = provider
        self.tools = tools
        self.threshold = threshold
        self.diagnose_attempts = diagnose_attempts
        self.fix_attempts = fix_attempts
        self.top_k = top_k
        self.features = features or Features()

    async def diagnose(self, ticket: Ticket, results: list[ToolResult]) -> ReasonerResult:
        """Run the calls and return the final diagnosis with its bookkeeping."""
        pool = {r.id: r for t in results for r in t.records}
        out = ReasonerResult(diagnosis=self._failed(ticket, "not run"))
        candidates = self._candidates(ticket, list(pool.values()))
        if self.features.votes > 1:
            sample = await self._vote(ticket, pool, out, candidates)
        else:
            sample = await self._diagnose(ticket, pool, out, candidates)
        out.hybrid = sample.hybrid
        draft = sample.draft
        if draft is None:
            out.diagnosis = self._finalize(
                self._failed(ticket, "Validation failed:\n" + "\n".join(out.errors)), results
            )
            return out
        out.draft = draft
        if draft.escalate:
            out.diagnosis = self._finalize(Diagnosis(**draft.model_dump()), results)
            return out
        rule_fix = self._rule_suggestion(draft, candidates)
        fix = await self._fix(ticket, draft, out, pool, rule_fix)
        if fix is None:
            if out.verifier_notes:
                reason = (
                    "The fix passed the dry run, but the review found cited errors it does not "
                    "explain:\n" + "\n".join(out.verifier_notes)
                )
            else:
                failed = [e for e in out.errors if e.startswith("fix")]
                reason = (
                    "The diagnosis passed validation, but no change set passed the dry run:\n"
                    + "\n".join(failed)
                )
            d = Diagnosis(**{**draft.model_dump(), "escalate": True, "escalation_reason": reason})
            out.diagnosis = self._finalize(d, results)
            return out
        out.diagnosis = self._finalize(Diagnosis(**draft.model_dump(), proposed_fix=fix), results)
        return out

    # ------------------------------------------------------------------ hybrid

    def _candidates(self, ticket: Ticket, records: list[EvidenceRecord]) -> list[dict[str, Any]]:
        if not self.features.hybrid or self.tools.candidates is None:
            return []
        pool = {r.id for r in records}
        objects = {normalize_object(o) for i in pool if (o := evidence_object(i))}
        usable = []
        for c in self.tools.candidates(ticket, records):
            # Only candidates built from returned records: the same rule the model is held to.
            if not c.get("object") or normalize_object(c["object"]) not in objects:
                continue
            c = {**c, "cited": [i for i in c.get("cited", []) if i in pool]}
            usable.append(c)
        return [{**c, "id": f"C{i}"} for i, c in enumerate(usable, start=1)]

    @staticmethod
    def _render_candidates(candidates: list[dict[str, Any]], refs: References) -> list[str]:
        numbers = {r.id: f"E{i}" for i, r in enumerate(refs.evidence, start=1)}
        objects = {normalize_object(o): f"O{i}" for i, o in enumerate(refs.objects, start=1)}
        lines = []
        for c in candidates:
            cites = ", ".join(numbers[i] for i in c["cited"] if i in numbers) or "none shown"
            why = _CITATION.sub(
                lambda m: f"[{numbers[m[1]]}]" if m[1] in numbers else "", c["rationale"]
            )
            ops = json.dumps(c.get("change_set", []), ensure_ascii=False)[:300]
            obj_no = objects.get(normalize_object(c["object"]), "?")
            lines.append(
                f"{c['id']} (rule '{c['rule']}'): category {c['category']}, object {obj_no} "
                f"{c['object']}; cites {cites}. Rationale: {why.strip()} "
                f"Proposed change ({c.get('fix_type', '')}): {ops}"
            )
        return lines

    @staticmethod
    def _path(draft: DiagnosisDraft, candidates: list[dict[str, Any]], raw: dict[str, Any]) -> str:
        """Which path produced the final answer: kept, edited, own (or escalated)."""
        if draft.escalate:
            return "escalated"
        obj = normalize_object(draft.root_cause_object or "")
        same_obj = [c for c in candidates if normalize_object(c["object"]) == obj]
        if any(c["category"] == draft.root_cause_category for c in same_obj):
            return "kept"
        chosen = str(raw.get("chosen_candidate") or "").strip().upper()
        if same_obj or chosen in {c["id"] for c in candidates}:
            return "edited"
        return "own"

    def _rule_suggestion(
        self, draft: DiagnosisDraft, candidates: list[dict[str, Any]]
    ) -> Suggestion | None:
        """A kept or edited rule candidate's change set, offered as a suggestion if it dry-runs."""
        obj = normalize_object(draft.root_cause_object or "")
        for c in candidates:
            if normalize_object(c["object"]) != obj or not c.get("change_set"):
                continue
            try:
                fix = ProposedFix.model_validate(
                    {"type": c["fix_type"], "description": "rule", "change_set": c["change_set"]}
                )
            except ValidationError:
                return None
            if self.tools.check_change_set(fix.change_set):
                return None
            return Suggestion(
                id="R1",
                kind="rule",
                rationale=f"the rule candidate {c['id']} ({c['rule']}) the diagnosis agrees with",
                change_set=fix.change_set,
            )
        return None

    # ------------------------------------------------------------------ call 1

    async def _diagnose(
        self,
        ticket: Ticket,
        pool: dict[str, EvidenceRecord],
        out: ReasonerResult,
        candidates: list[dict[str, Any]],
        *,
        sample: int = 0,
        temperature: float | None = None,
        label: str = "",
    ) -> _Sample:
        records = list(pool.values())
        cited: list[str] = []
        keep_rule = [i for c in candidates for i in c["cited"]]
        feedback: str | None = None
        tag = f"v{sample + 1}." if label else ""
        for attempt in range(1, self.diagnose_attempts + 1):
            shown = rank_evidence(
                records, ticket, top_k=self.top_k, keep=list(dict.fromkeys([*cited, *keep_rule]))
            )
            refs = References.build(shown, records)
            tables = sorted({o.partition("/")[0] for o in refs.objects})
            schemas = [s for t in tables if (s := self.tools.schema_for(t)) is not None]
            rendered = self._render_candidates(candidates, refs) if candidates else None
            prompt = Prompt(
                "diagnose",
                diagnose_prompt(ticket, refs, schemas, self.tools.writable, feedback, rendered),
                context={
                    "ticket": ticket.model_dump(),
                    "evidence": [r.model_dump() for r in records],
                },
                schema=DIAGNOSE_HYBRID_SCHEMA if candidates else DIAGNOSE_SCHEMA,
                temperature=temperature,
                sample=sample,
            )
            completion = await self.provider.complete(prompt)
            out.calls.append(_record(f"diagnose#{tag}{attempt}", completion))
            draft, problems, cited_now, raw = self._validate(ticket, completion.text, pool, refs)
            cited = list(dict.fromkeys([*cited, *cited_now]))
            if draft is not None and not problems:
                hybrid = None
                if candidates:
                    hybrid = {
                        "candidates": [
                            {k: c[k] for k in ("id", "rule", "category", "object")}
                            for c in candidates
                        ],
                        "verdicts": raw.get("candidate_verdicts") or [],
                        "chosen": raw.get("chosen_candidate"),
                        "path": self._path(draft, candidates, raw),
                    }
                return _Sample(draft, hybrid)
            out.errors += [f"{label}diagnose attempt {attempt}: {p}" for p in problems]
            feedback = "\n".join(f"- {p}" for p in problems)
        return _Sample(None)

    def _validate(
        self, ticket: Ticket, text: str, pool: dict[str, EvidenceRecord], refs: References
    ) -> tuple[DiagnosisDraft | None, list[str], list[str], dict[str, Any]]:
        try:
            raw = parse_json_object(text)
        except ValueError as exc:
            return None, [f"output is not valid JSON: {str(exc)[:200]}"], [], {}
        problems = refs.resolve(raw)
        raw["ticket_id"] = ticket.id
        try:
            d = DiagnosisDraft.model_validate(raw)
        except ValidationError as exc:
            return None, [*problems, f"output is not a valid diagnosis: {str(exc)[:400]}"], [], raw
        cited = [c.id for c in d.evidence if c.id in pool]
        return d, problems + check_citations(d, pool), cited, raw

    # ------------------------------------------------------------------ voting

    async def _vote(
        self,
        ticket: Ticket,
        pool: dict[str, EvidenceRecord],
        out: ReasonerResult,
        candidates: list[dict[str, Any]],
    ) -> _Sample:
        """Sample the diagnosis N times; keep a strict majority, else escalate."""
        n = self.features.votes
        samples = [
            await self._diagnose(
                ticket,
                pool,
                out,
                candidates,
                sample=i,
                temperature=self.features.vote_temperature,
                label=f"vote {i + 1} ",
            )
            for i in range(n)
        ]

        def key(s: _Sample) -> str:
            if s.draft is None:
                return "invalid"
            if s.draft.escalate:
                return "escalate"
            obj = normalize_object(s.draft.root_cause_object or "")
            return f"{s.draft.root_cause_category}|{obj}"

        keys = [key(s) for s in samples]
        out.votes = [
            {
                "sample": i + 1,
                "answer": k,
                "confidence": s.draft.confidence if s.draft else None,
            }
            for i, (k, s) in enumerate(zip(keys, samples, strict=True))
        ]
        winner, count = Counter(keys).most_common(1)[0]
        out.vote_agreement = count / n
        if count * 2 <= n:
            return _Sample(self._no_majority(ticket, samples, keys), None)
        members = [s for s, k in zip(samples, keys, strict=True) if k == winner]
        if winner == "invalid":
            return _Sample(None)
        best = max(members, key=lambda s: s.draft.confidence if s.draft else 0.0)
        assert best.draft is not None
        if winner == "escalate":
            return best
        # Union the majority's citations; they all came from validated drafts, and the
        # merged draft is checked again before it is used.
        seen: dict[str, Any] = {}
        for s in members:
            assert s.draft is not None
            for c in s.draft.evidence:
                seen.setdefault(c.id, c)
        factor = 1.0 if count == n else self.features.vote_discount
        merged = best.draft.model_copy(
            update={
                "evidence": list(seen.values()),
                "confidence": round(best.draft.confidence * factor, 4),
            }
        )
        problems = check_citations(merged, pool)
        if problems:
            out.errors += [f"vote merge: {p}" for p in problems]
            return best
        return _Sample(merged, best.hybrid)

    @staticmethod
    def _no_majority(ticket: Ticket, samples: list[_Sample], keys: list[str]) -> DiagnosisDraft:
        lines = []
        for i, (s, k) in enumerate(zip(samples, keys, strict=True), start=1):
            if s.draft is None:
                lines.append(f"- sample {i}: no valid diagnosis")
            elif s.draft.escalate:
                lines.append(f"- sample {i}: escalate ({(s.draft.escalation_reason or '')[:120]})")
            else:
                cites = ", ".join(c.id for c in s.draft.evidence[:4])
                lines.append(
                    f"- sample {i}: {k.replace('|', ' on ')} "
                    f"(confidence {s.draft.confidence:.2f}; evidence {cites})"
                )
        return DiagnosisDraft(
            ticket_id=ticket.id,
            root_cause="Repeated samples of the diagnosis did not agree on a root cause.",
            root_cause_category="unknown",
            root_cause_object=None,
            evidence=[],
            confidence=0.0,
            escalate=True,
            escalation_reason="No majority among the diagnosis samples. Competing hypotheses:\n"
            + "\n".join(lines),
        )

    # ------------------------------------------------------------------ call 2

    async def _fix(
        self,
        ticket: Ticket,
        draft: DiagnosisDraft,
        out: ReasonerResult,
        pool: dict[str, EvidenceRecord],
        rule_fix: Suggestion | None = None,
    ) -> ProposedFix | None:
        records = list(pool.values())
        obj = draft.root_cause_object or ""
        context = self.tools.fix_context(obj)
        out.suggestions = ([rule_fix] if rule_fix else []) + self.tools.suggest(obj)
        by_id = {s.id: s for s in out.suggestions}
        signatures = {canonical(s.change_set): s.id for s in out.suggestions}
        rendered = [s.render() for s in out.suggestions]
        feedback: str | None = None
        rejected_by_review = 0
        for attempt in range(1, self.fix_attempts + 1):
            prompt = Prompt(
                "fix",
                fix_prompt(ticket, draft, context, rendered, self.tools.writable, feedback),
                context={
                    "ticket": ticket.model_dump(),
                    "draft": draft.model_dump(),
                    "evidence": [r.model_dump() for r in records],
                    "suggestions": [
                        {
                            "id": s.id,
                            "kind": s.kind,
                            "change_set": [op.model_dump() for op in s.change_set],
                        }
                        for s in out.suggestions
                    ],
                },
                schema=FIX_SCHEMA,
            )
            completion = await self.provider.complete(prompt)
            out.calls.append(_record(f"fix#{attempt}", completion))
            fix, problems = self._validate_fix(completion.text, by_id)
            if fix is not None and not problems:
                problems = system_problems(draft.root_cause_object, fix.change_set)
                problems += self.tools.check_change_set(fix.change_set)
            matched = signatures.get(canonical(fix.change_set)) if fix else None
            record = FixAttempt(
                attempt=attempt,
                ok=not problems,
                problems=problems,
                matched_suggestion=matched,
                change_set=[op.model_dump() for op in fix.change_set] if fix else None,
            )
            out.fix_attempts.append(record)
            if fix is not None and not problems and self._reviewing():
                verdict = await self._verify(ticket, draft, fix, pool, out, attempt)
                record.verifier = verdict
                if verdict["verdict"] != "accept":
                    # The review can only reject: the attempt no longer counts as valid.
                    record.ok = False
                    record.problems = list(verdict["notes"])
                    rejected_by_review += 1
                    out.errors += [
                        f"fix attempt {attempt}: verifier: {n}" for n in verdict["notes"]
                    ]
                    if rejected_by_review >= 2 or attempt == self.fix_attempts:
                        out.verifier_notes = list(verdict["notes"])
                        return None
                    feedback = "A REVIEWER REJECTED THAT FIX:\n" + "\n".join(
                        f"- {n}" for n in verdict["notes"]
                    )
                    continue
            if fix is not None and not problems:
                out.verifier_notes = []
                return fix
            out.errors += [f"fix attempt {attempt}: {p}" for p in problems]
            feedback = "\n".join(f"- {p}" for p in problems)
        return None

    @staticmethod
    def _validate_fix(
        text: str, suggestions: dict[str, Suggestion]
    ) -> tuple[ProposedFix | None, list[str]]:
        try:
            raw = parse_json_object(text)
        except ValueError as exc:
            return None, [f"output is not valid JSON: {str(exc)[:200]}"]
        if not raw.get("change_set") and isinstance(raw.get("suggestion"), str):
            chosen = suggestions.get(raw["suggestion"].strip().upper())
            if chosen is None:
                return None, [f"suggestion {raw['suggestion']!r} does not exist"]
            raw["change_set"] = [op.model_dump() for op in chosen.change_set]
            raw.setdefault("type", chosen.change_set[0].op)
        raw.setdefault("description", "")
        try:
            return ProposedFix.model_validate(
                {k: raw.get(k) for k in ("type", "description", "change_set")}
            ), []
        except ValidationError as exc:
            return None, [f"output is not a valid change set: {str(exc)[:400]}"]

    # ------------------------------------------------------------------ verifier

    def _reviewing(self) -> bool:
        return self.features.verifier and self.tools.preview is not None

    async def _verify(
        self,
        ticket: Ticket,
        draft: DiagnosisDraft,
        fix: ProposedFix,
        pool: dict[str, EvidenceRecord],
        out: ReasonerResult,
        attempt: int,
    ) -> dict[str, Any]:
        """Does the change remove the cause of every cited error? Can only reject.

        v1 asked whether the change touched the row each cited record was about. On the
        first 20 Gemini dev tickets it rejected 8 of 15 correct fixes (and no wrong one):
        a cancelled job or an IDoc status is logged on a different row from the one the fix
        changes. v2 asks the review to mark each record error or context and to judge
        whether the change removes each error's cause."""
        assert self.tools.preview is not None
        cited = [pool[c.id] for c in draft.evidence if c.id in pool]
        # Every cited record, error-like ones first; the review says which are errors.
        errors = sorted(cited, key=lambda r: not SEVERE.search(r.text))[:8]
        refs = [f"V{i}" for i in range(1, len(errors) + 1)]
        error_lines = [f"{v} [{r.id}] {r.text[:200]}" for v, r in zip(refs, errors, strict=True)]
        diff_lines = [_render_diff(d) for d in self.tools.preview(fix.change_set)]
        prompt = Prompt(
            "verify",
            verify_prompt(ticket, draft.root_cause, error_lines, diff_lines),
            context={"refs": refs},
            schema=VERIFY_SCHEMA,
        )
        completion = await self.provider.complete(prompt)
        out.calls.append(_record(f"verify#{attempt}", completion))
        try:
            raw = parse_json_object(completion.text)
        except ValueError:
            raw = {}
        checks: dict[str, dict[str, Any]] = {}
        for c in raw.get("checks") or []:
            if isinstance(c, dict):
                ref = str(c.get("ref", "")).strip().strip("[]").upper()
                ref = ref if ref.startswith("V") else f"V{ref}"
                checks[ref] = c
        notes = []
        unexplained = []
        error_count = 0
        for v, r in zip(refs, errors, strict=True):
            c = checks.get(v)
            if c is None:
                unexplained.append(r.id)
                notes.append(f"{r.id}: the review did not cover this record")
                continue
            if c.get("kind") == "context":
                continue
            # Anything not marked context counts as an error (a missing kind included).
            error_count += 1
            if c.get("explained") is not True:
                unexplained.append(r.id)
                notes.append(f"{r.id}: not explained by the change ({str(c.get('why', ''))[:200]})")
        if raw and checks and not error_count and not notes:
            notes.append("the review found no error among the cited records for the fix to address")
        if not raw:
            notes.append("the review reply was not valid JSON, so the fix was not accepted")
        verdict = "accept" if raw and not notes and raw.get("verdict") == "accept" else "reject"
        if verdict == "reject" and not notes:
            notes.append("the reviewer rejected the fix without naming an unexplained error")
        return {"verdict": verdict, "unexplained": unexplained, "notes": notes}

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _failed(ticket: Ticket, reason: str) -> Diagnosis:
        return Diagnosis(
            ticket_id=ticket.id,
            root_cause="The agent could not produce a diagnosis that passed validation.",
            root_cause_category="unknown",
            confidence=0.0,
            escalate=True,
            escalation_reason=reason,
        )

    def _finalize(self, d: Diagnosis, results: list[ToolResult]) -> Diagnosis:
        if not d.escalate and d.confidence < self.threshold:
            reason = (
                f"Confidence {d.confidence:.2f} is below the {self.threshold:.2f} threshold, "
                "so no fix is proposed for approval."
            )
            return d.model_copy(
                update={"escalate": True, "escalation_reason": handover_summary(d, results, reason)}
            )
        if d.escalate:
            reason = d.escalation_reason or "The agent escalated without a reason."
            return d.model_copy(update={"escalation_reason": handover_summary(d, results, reason)})
        return d


def _render_diff(d: RowDiff) -> str:
    key = ",".join(f"{k}={v}" for k, v in sorted(d.key.items()))
    if d.before is None:
        return f"{d.table}/{key}: inserted {json.dumps(d.after, ensure_ascii=False)[:300]}"
    if d.after is None:
        return f"{d.table}/{key}: deleted"
    changed = {k: (d.before.get(k), v) for k, v in d.after.items() if d.before.get(k) != v}
    parts = [f"{k}: {old!r} -> {new!r}" for k, (old, new) in changed.items()]
    return f"{d.table}/{key}: " + ("; ".join(parts) or "no field changes")
