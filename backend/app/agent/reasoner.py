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

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from pydantic import ValidationError

from app.agent.evidence_rank import DEFAULT_TOP_K, rank_evidence
from app.agent.prompts import (
    DIAGNOSE_SCHEMA,
    FIX_SCHEMA,
    diagnose_prompt,
    fix_prompt,
    parse_json_object,
)
from app.agent.providers import Completion, Prompt, Provider
from app.agent.refs import References, evidence_object
from app.fixes.context import FixContext
from app.fixes.suggest import Suggestion, canonical
from app.landscape import TableSchema
from app.models import (
    ChangeOp,
    Diagnosis,
    DiagnosisDraft,
    EvidenceRecord,
    FixAttempt,
    LLMCall,
    ProposedFix,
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
    )


@dataclass
class ReasonerResult:
    """What the two calls produced, plus everything the eval needs to score each stage."""

    diagnosis: Diagnosis
    calls: list[LLMCall] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    draft: DiagnosisDraft | None = None
    fix_attempts: list[FixAttempt] = field(default_factory=list)
    suggestions: list[Suggestion] = field(default_factory=list)


@dataclass
class ReasonerTools:
    """Read-only access to the landscape that the fix step needs."""

    check_change_set: ChangeSetChecker
    schema_for: SchemaLookup
    fix_context: FixContextBuilder
    suggest: SuggestionSource
    writable: list[str]


class Reasoner:
    """Gets a validated ``Diagnosis`` (with its fix) for one ticket from the provider."""

    def __init__(
        self,
        provider: Provider,
        tools: ReasonerTools,
        *,
        threshold: float = CONFIDENCE_THRESHOLD,
        diagnose_attempts: int = DIAGNOSE_ATTEMPTS,
        fix_attempts: int = FIX_ATTEMPTS,
        top_k: int = DEFAULT_TOP_K,
    ) -> None:
        self.provider = provider
        self.tools = tools
        self.threshold = threshold
        self.diagnose_attempts = diagnose_attempts
        self.fix_attempts = fix_attempts
        self.top_k = top_k

    async def diagnose(self, ticket: Ticket, results: list[ToolResult]) -> ReasonerResult:
        """Run both calls and return the final diagnosis with its bookkeeping."""
        pool = {r.id: r for t in results for r in t.records}
        out = ReasonerResult(diagnosis=self._failed(ticket, "not run"))
        draft = await self._diagnose(ticket, pool, out)
        if draft is None:
            out.diagnosis = self._finalize(
                self._failed(ticket, "Validation failed:\n" + "\n".join(out.errors)), results
            )
            return out
        out.draft = draft
        if draft.escalate:
            out.diagnosis = self._finalize(Diagnosis(**draft.model_dump()), results)
            return out
        fix = await self._fix(ticket, draft, out, list(pool.values()))
        if fix is None:
            failed = [e for e in out.errors if e.startswith("fix")]
            reason = "The diagnosis passed validation, but no change set passed the dry run:\n"
            d = Diagnosis(
                **{
                    **draft.model_dump(),
                    "escalate": True,
                    "escalation_reason": reason + "\n".join(failed),
                }
            )
            out.diagnosis = self._finalize(d, results)
            return out
        out.diagnosis = self._finalize(Diagnosis(**draft.model_dump(), proposed_fix=fix), results)
        return out

    # ------------------------------------------------------------------ call 1

    async def _diagnose(
        self, ticket: Ticket, pool: dict[str, EvidenceRecord], out: ReasonerResult
    ) -> DiagnosisDraft | None:
        records = list(pool.values())
        cited: list[str] = []
        feedback: str | None = None
        for attempt in range(1, self.diagnose_attempts + 1):
            shown = rank_evidence(records, ticket, top_k=self.top_k, keep=cited)
            refs = References.build(shown, records)
            tables = sorted({o.partition("/")[0] for o in refs.objects})
            schemas = [s for t in tables if (s := self.tools.schema_for(t)) is not None]
            prompt = Prompt(
                "diagnose",
                diagnose_prompt(ticket, refs, schemas, self.tools.writable, feedback),
                context={
                    "ticket": ticket.model_dump(),
                    "evidence": [r.model_dump() for r in records],
                },
                schema=DIAGNOSE_SCHEMA,
            )
            completion = await self.provider.complete(prompt)
            out.calls.append(_record(f"diagnose#{attempt}", completion))
            draft, problems, cited_now = self._validate(ticket, completion.text, pool, refs)
            cited = list(dict.fromkeys([*cited, *cited_now]))
            if not problems:
                return draft
            out.errors += [f"diagnose attempt {attempt}: {p}" for p in problems]
            feedback = "\n".join(f"- {p}" for p in problems)
        return None

    def _validate(
        self, ticket: Ticket, text: str, pool: dict[str, EvidenceRecord], refs: References
    ) -> tuple[DiagnosisDraft | None, list[str], list[str]]:
        try:
            raw = parse_json_object(text)
        except ValueError as exc:
            return None, [f"output is not valid JSON: {str(exc)[:200]}"], []
        problems = refs.resolve(raw)
        raw["ticket_id"] = ticket.id
        try:
            d = DiagnosisDraft.model_validate(raw)
        except ValidationError as exc:
            return None, [*problems, f"output is not a valid diagnosis: {str(exc)[:400]}"], []
        cited = [c.id for c in d.evidence if c.id in pool]
        return d, problems + check_citations(d, pool), cited

    # ------------------------------------------------------------------ call 2

    async def _fix(
        self,
        ticket: Ticket,
        draft: DiagnosisDraft,
        out: ReasonerResult,
        records: list[EvidenceRecord],
    ) -> ProposedFix | None:
        obj = draft.root_cause_object or ""
        context = self.tools.fix_context(obj)
        out.suggestions = self.tools.suggest(obj)
        by_id = {s.id: s for s in out.suggestions}
        signatures = {canonical(s.change_set): s.id for s in out.suggestions}
        rendered = [s.render() for s in out.suggestions]
        feedback: str | None = None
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
                problems = self.tools.check_change_set(fix.change_set)
            matched = signatures.get(canonical(fix.change_set)) if fix else None
            out.fix_attempts.append(
                FixAttempt(
                    attempt=attempt, ok=not problems, problems=problems, matched_suggestion=matched
                )
            )
            if fix is not None and not problems:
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
