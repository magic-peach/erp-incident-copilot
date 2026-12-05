"""Ask the model for a structured diagnosis and enforce the citation rules.

A diagnosis is rejected (and retried once, with the problems fed back) when:
- the reply isn't valid JSON for the ``Diagnosis`` schema;
- a cited evidence ID was never returned by a tool (invented evidence);
- a sentence of ``root_cause`` has no citation (for a non-escalated diagnosis);
- ``root_cause_object`` isn't the object of any returned record;
- the change set doesn't apply to the current landscape.

Two rejections produce an escalation. A confidence below the threshold also
escalates, with a handover summary for an L2 consultant.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from pydantic import ValidationError

from app.agent.prompts import diagnose_prompt, parse_json_object
from app.agent.providers import Prompt, Provider
from app.models import ChangeOp, Diagnosis, EvidenceRecord, LLMCall, Ticket, ToolResult

CONFIDENCE_THRESHOLD = 0.6
_CITATION = re.compile(r"\[([^\[\]]+)\]")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")

ChangeSetChecker = Callable[[list[ChangeOp]], list[str]]


def evidence_object(evidence_id: str) -> str | None:
    """The object an evidence ID points at (``config:T001K/BWKEY=1100#absent`` -> ``T001K/BWKEY=1100``)."""
    prefix, _, rest = evidence_id.partition(":")
    if prefix not in ("config", "auth", "md") or rest.startswith("SU53/"):
        return None
    return rest.removesuffix("#absent")


def normalize_object(obj: str) -> str:
    """Case- and order-insensitive form of ``TABLE/K=V,...`` for comparisons."""
    table, _, rest = obj.strip().partition("/")
    pairs = sorted(p.strip().upper() for p in rest.split(",") if p.strip())
    return f"{table.strip().upper()}/{','.join(pairs)}"


def check_citations(d: Diagnosis, pool: dict[str, EvidenceRecord]) -> list[str]:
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
            # Show the valid object names for the table records the model cited.
            hints = list(dict.fromkeys(o for i in cited if i in pool and (o := evidence_object(i))))
            hint = f" Objects of the records you cited: {', '.join(hints[:6])}." if hints else ""
            problems.append(
                f"root_cause_object {d.root_cause_object!r} is not the object of any "
                "returned record (use the table part of an evidence ID, without the prefix)." + hint
            )
    else:
        problems.append("root_cause_object is missing")
    return problems


def handover_summary(d: Diagnosis, results: list[ToolResult], reason: str) -> str:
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


class Reasoner:
    """Gets a validated ``Diagnosis`` for one ticket from the provider."""

    def __init__(
        self,
        provider: Provider,
        check_change_set: ChangeSetChecker,
        threshold: float = CONFIDENCE_THRESHOLD,
    ) -> None:
        self.provider = provider
        self.check_change_set = check_change_set
        self.threshold = threshold

    async def diagnose(
        self, ticket: Ticket, results: list[ToolResult]
    ) -> tuple[Diagnosis, list[LLMCall], list[str]]:
        """Return the diagnosis, the model calls made, and any validation errors seen."""
        pool = {r.id: r for t in results for r in t.records}
        records = list(pool.values())
        calls: list[LLMCall] = []
        errors: list[str] = []
        feedback: str | None = None
        diagnosis: Diagnosis | None = None
        for attempt in (1, 2):
            prompt = Prompt(
                "diagnose",
                diagnose_prompt(ticket, records, feedback),
                context={
                    "ticket": ticket.model_dump(),
                    "evidence": [r.model_dump() for r in records],
                },
            )
            completion = await self.provider.complete(prompt)
            calls.append(
                LLMCall(
                    purpose=f"diagnose#{attempt}",
                    provider=completion.provider,
                    backend=completion.backend,
                    model=completion.model,
                    latency_ms=completion.latency_ms,
                    failovers=completion.failovers,
                    cached=completion.cached,
                )
            )
            candidate, problems = self._validate(ticket, completion.text, pool)
            if not problems:
                diagnosis = candidate
                break
            errors += [f"attempt {attempt}: {p}" for p in problems]
            feedback = "\n".join(f"- {p}" for p in problems)
        if diagnosis is None:
            diagnosis = Diagnosis(
                ticket_id=ticket.id,
                root_cause="The agent could not produce a diagnosis that passed validation.",
                root_cause_category="unknown",
                confidence=0.0,
                escalate=True,
                escalation_reason="Validation failed twice:\n" + "\n".join(errors),
            )
        return self._finalize(diagnosis, results), calls, errors

    def _validate(
        self, ticket: Ticket, text: str, pool: dict[str, EvidenceRecord]
    ) -> tuple[Diagnosis | None, list[str]]:
        try:
            raw = parse_json_object(text)
            raw["ticket_id"] = ticket.id
            for citation in raw.get("evidence") or []:
                if isinstance(citation, dict) and isinstance(citation.get("id"), str):
                    citation["id"] = citation["id"].strip().strip("[]").strip()
            d = Diagnosis.model_validate(raw)
        except (ValueError, ValidationError) as exc:
            return None, [f"output is not a valid diagnosis: {str(exc)[:400]}"]
        problems = check_citations(d, pool)
        if d.proposed_fix is not None and not d.escalate:
            problems += [
                f"change_set: {p}" for p in self.check_change_set(d.proposed_fix.change_set)
            ]
        return d, problems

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
