"""The agent loop: plan tool calls, run them, then ask the reasoner for a diagnosis."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from app.agent.prompts import parse_json_object, plan_prompt
from app.agent.providers import Prompt, Provider
from app.agent.reasoner import Reasoner
from app.agent.tools import ToolBox
from app.fixes.planner import check_change_set
from app.models import ChangeOp, EvidenceRecord, Investigation, LLMCall, Ticket, ToolResult

MAX_TOOL_CALLS = 8
MAX_PLAN_ROUNDS = 4

# Called for every tool call: (tool result). The API uses it to write the audit log.
ToolObserver = Callable[[ToolResult], None]


class Investigator:
    """Runs one investigation with a budget of at most ``max_tool_calls`` tool calls."""

    def __init__(
        self,
        tools: ToolBox,
        provider: Provider,
        *,
        max_tool_calls: int = MAX_TOOL_CALLS,
        max_rounds: int = MAX_PLAN_ROUNDS,
        on_tool_call: ToolObserver | None = None,
    ) -> None:
        self.tools = tools
        self.provider = provider
        self.max_tool_calls = max_tool_calls
        self.max_rounds = max_rounds
        self.on_tool_call = on_tool_call

    def _check_change_set(self, change_set: list[ChangeOp]) -> list[str]:
        return check_change_set(change_set, self.tools.ls)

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
        for attempt in (1, 2):
            prompt = Prompt(
                "plan",
                plan_prompt(ticket, records, notes, budget, feedback),
                context={
                    "ticket": ticket.model_dump(),
                    "evidence": [r.model_dump() for r in records],
                    "calls_made": made,
                    "round": round_no,
                    "budget_left": budget,
                },
            )
            completion = await self.provider.complete(prompt)
            llm_calls.append(
                LLMCall(
                    purpose=f"plan#{round_no + 1}",
                    provider=completion.provider,
                    backend=completion.backend,
                    model=completion.model,
                    latency_ms=completion.latency_ms,
                    failovers=completion.failovers,
                    cached=completion.cached,
                )
            )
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
        budget = self.max_tool_calls

        for round_no in range(self.max_rounds):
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

        reasoner = Reasoner(self.provider, self._check_change_set)
        diagnosis, diag_calls, diag_errors = await reasoner.diagnose(ticket, results)
        return Investigation(
            ticket_id=ticket.id,
            diagnosis=diagnosis,
            tool_results=results,
            llm_calls=llm_calls + diag_calls,
            validation_errors=errors + diag_errors,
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
