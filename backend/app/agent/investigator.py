"""The agent loop: plan tool calls, run them, then diagnose and write the fix."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from app.agent import heuristics
from app.agent.evidence_rank import DEFAULT_TOP_K, rank_evidence
from app.agent.prompts import PLAN_SCHEMA, parse_json_object, plan_prompt
from app.agent.providers import Prompt, Provider
from app.agent.reasoner import (
    CONFIDENCE_THRESHOLD,
    DIAGNOSE_ATTEMPTS,
    FIX_ATTEMPTS,
    Reasoner,
    ReasonerTools,
    _record,
)
from app.agent.tools import ToolBox
from app.config import Features, Settings
from app.fixes.context import build_fix_context
from app.fixes.planner import check_change_set, plan_change_set, writable_tables
from app.fixes.suggest import suggest_fixes
from app.landscape import TableSchema
from app.memory import FixMemory
from app.models import ChangeOp, EvidenceRecord, Investigation, LLMCall, Ticket, ToolResult

MAX_TOOL_CALLS = 8
MAX_PLAN_ROUNDS = 4

# Called for every tool call: (tool result). The API uses it to write the audit log.
ToolObserver = Callable[[ToolResult], None]


@dataclass(frozen=True)
class AgentLimits:
    """Budgets and retry counts for one investigation."""

    max_tool_calls: int = MAX_TOOL_CALLS
    max_rounds: int = MAX_PLAN_ROUNDS
    diagnose_attempts: int = DIAGNOSE_ATTEMPTS
    fix_attempts: int = FIX_ATTEMPTS
    evidence_top_k: int = DEFAULT_TOP_K
    threshold: float = CONFIDENCE_THRESHOLD
    features: Features = field(default_factory=Features)


def agent_limits(settings: Settings) -> AgentLimits:
    """Limits from the environment (DIAGNOSE_ATTEMPTS, FIX_ATTEMPTS, EVIDENCE_TOP_K)."""
    return AgentLimits(
        diagnose_attempts=settings.diagnose_attempts,
        fix_attempts=settings.fix_attempts,
        evidence_top_k=settings.evidence_top_k,
        features=settings.features,
    )


class Investigator:
    """Runs one investigation with a budget of at most ``limits.max_tool_calls`` tool calls."""

    def __init__(
        self,
        tools: ToolBox,
        provider: Provider,
        *,
        limits: AgentLimits | None = None,
        on_tool_call: ToolObserver | None = None,
        memory: FixMemory | None = None,
    ) -> None:
        self.tools = tools
        self.provider = provider
        self.limits = limits or AgentLimits()
        self.on_tool_call = on_tool_call
        # MEMORY=on: similar past fixes join the evidence before the diagnosis.
        self.memory = memory if self.limits.features.memory else None

    # ------------------------------------------------------------------ read-only helpers

    def _check_change_set(self, change_set: list[ChangeOp]) -> list[str]:
        return check_change_set(change_set, self.tools.ls)

    def _schema_for(self, table: str) -> TableSchema | None:
        try:
            return self.tools.ls.schema_for(table)
        except KeyError:
            return None

    def reasoner(self) -> Reasoner:
        """The two-call reasoner, bound to this investigator's landscape and limits."""
        ls = self.tools.ls
        return Reasoner(
            self.provider,
            ReasonerTools(
                check_change_set=self._check_change_set,
                schema_for=self._schema_for,
                fix_context=lambda obj: build_fix_context(ls, obj),
                suggest=lambda obj: suggest_fixes(ls, obj),
                writable=writable_tables(ls),
                candidates=_rule_candidates,
                preview=lambda change_set: plan_change_set(change_set, ls).diffs,
            ),
            threshold=self.limits.threshold,
            diagnose_attempts=self.limits.diagnose_attempts,
            fix_attempts=self.limits.fix_attempts,
            top_k=self.limits.evidence_top_k,
            features=self.limits.features,
        )

    # ------------------------------------------------------------------ planning

    async def _plan(
        self,
        ticket: Ticket,
        records: list[EvidenceRecord],
        notes: list[str],
        made: list[dict[str, Any]],
        round_no: int,
        budget: int,
        llm_calls: list[LLMCall],
        errors: list[str],
    ) -> dict[str, Any] | None:
        """Ask for the next tool calls; retry once if the reply isn't valid JSON."""
        feedback: str | None = None
        shown = rank_evidence(records, ticket, top_k=self.limits.evidence_top_k)
        for attempt in (1, 2):
            prompt = Prompt(
                "plan",
                plan_prompt(ticket, shown, notes, budget, feedback, self.tools.specs),
                context={
                    "ticket": ticket.model_dump(),
                    "evidence": [r.model_dump() for r in records],
                    "calls_made": made,
                    "round": round_no,
                    "budget_left": budget,
                },
                schema=PLAN_SCHEMA,
            )
            completion = await self.provider.complete(prompt)
            llm_calls.append(_record(f"plan#{round_no + 1}", completion))
            try:
                return parse_json_object(completion.text)
            except ValueError as exc:
                feedback = str(exc)
                errors.append(f"plan round {round_no + 1} attempt {attempt}: {exc}")
        return None

    async def investigate(self, ticket: Ticket) -> Investigation:
        """Collect evidence for ``ticket`` and return the validated diagnosis."""
        results: list[ToolResult] = []
        llm_calls: list[LLMCall] = []
        errors: list[str] = []
        made: list[dict[str, Any]] = []
        budget = self.limits.max_tool_calls

        for round_no in range(self.limits.max_rounds):
            if budget <= 0:
                break
            records = [r for t in results for r in t.records]
            notes = [f"{t.tool}: {t.note}" for t in results if t.note]
            reply = await self._plan(
                ticket, records, notes, made, round_no, budget, llm_calls, errors
            )
            if reply is None:
                break
            executed = 0
            for call in _calls(reply):
                if budget <= 0:
                    break
                if call in made:
                    continue
                made.append(call)
                result = self.tools.call(call["tool"], call["args"])
                results.append(result)
                budget -= 1
                executed += 1
                if self.on_tool_call:
                    self.on_tool_call(result)
            if reply.get("done") is True or executed == 0:
                break

        inv = await self.diagnose_from(ticket, results)
        return inv.model_copy(
            update={
                "llm_calls": llm_calls + inv.llm_calls,
                "validation_errors": errors + inv.validation_errors,
            }
        )

    async def diagnose_from(self, ticket: Ticket, results: list[ToolResult]) -> Investigation:
        """Skip planning: diagnose and fix from ``results`` as given (used by the eval)."""
        if self.memory is not None and (found := self.memory.result(ticket)) is not None:
            results = [*results, found]
            if self.on_tool_call:
                self.on_tool_call(found)
        r = await self.reasoner().diagnose(ticket, results)
        return Investigation(
            ticket_id=ticket.id,
            diagnosis=r.diagnosis,
            tool_results=results,
            llm_calls=r.calls,
            validation_errors=r.errors,
            draft=r.draft,
            fix_attempts=r.fix_attempts,
            fix_suggestions=[
                {
                    "id": s.id,
                    "kind": s.kind,
                    "rationale": s.rationale,
                    "change_set": [op.model_dump() for op in s.change_set],
                }
                for s in r.suggestions
            ],
            hybrid=r.hybrid,
            votes=r.votes,
            vote_agreement=r.vote_agreement,
        )


def _rule_candidates(ticket: Ticket, records: list[EvidenceRecord]) -> list[dict[str, Any]]:
    """HYBRID=on: the rule set's candidate diagnoses for the returned records only."""
    return heuristics.candidates(
        {"ticket": ticket.model_dump(), "evidence": [r.model_dump() for r in records]}
    )


def _calls(reply: dict[str, Any]) -> list[dict[str, Any]]:
    """Well-formed ``{"tool", "args"}`` entries from a planner reply; others are dropped."""
    out = []
    for c in reply.get("calls") or []:
        if isinstance(c, dict) and isinstance(c.get("tool"), str):
            args = c.get("args") if isinstance(c.get("args"), dict) else {}
            # Round-trip through JSON so the duplicate check compares plain values.
            out.append(json.loads(json.dumps({"tool": c["tool"], "args": args})))
    return out
