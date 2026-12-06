"""A simulated approver for the MEMORY eval (dev split only).

After each ticket of a run, the "approver" decides what a careful consultant would have
done with the agent's fix, using the labels (which is why this lives in eval/):

- a fix that passed scoring is approved and kept in the run's memory;
- a fix that failed scoring is treated as approved, found not to help, and rolled back,
  so it is kept as a negative example (the realistic worst case for memory);
- an escalation leaves nothing.

The memory is built fresh for every run and rebuilt from the checkpoint on resume, so
nothing carries over between runs or into another split.
"""

from __future__ import annotations

from typing import Literal

from app.memory import FixMemory, MemoryEntry
from app.models import Investigation, Ticket

Decision = Literal["approve", "rollback"]


def decide(inv: Investigation, passed: bool) -> Decision | None:
    d = inv.diagnosis
    if d.escalate or d.proposed_fix is None:
        return None
    return "approve" if passed else "rollback"


def remember(
    memory: FixMemory, ticket: Ticket, inv: Investigation, passed: bool
) -> Decision | None:
    """Add the oracle's decision on ``inv`` to ``memory``; returns the decision."""
    decision = decide(inv, passed)
    if decision is None:
        return None
    d = inv.diagnosis
    assert d.proposed_fix is not None
    memory.add(
        MemoryEntry(
            number=memory.next_number(),
            ticket_id=ticket.id,
            ticket_text=f"{ticket.title} {ticket.description}",
            category=d.root_cause_category,
            root_cause_object=d.root_cause_object,
            fix_type=d.proposed_fix.type,
            change_set=[op.model_dump() for op in d.proposed_fix.change_set],
            summary=d.root_cause,
            rolled_back=decision == "rollback",
        )
    )
    return decision
