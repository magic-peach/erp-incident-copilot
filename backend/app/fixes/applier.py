"""Apply an approved change set to the runtime landscape copy, and roll it back.

Safety rules:
- Only the runtime copy (``runtime/landscape``) is ever written, never ``data/``.
- A change set is applied only when the stored decision for its proposal is
  ``approve``; the applier reads the decision from the store itself.
- The diff and the rollback plan are computed (by a dry run) and stored before
  anything is written. Writes are all-or-nothing across tables.
- Rollback first checks that the touched rows still look the way the apply left
  them, so it never overwrites someone else's later change.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from app.fixes.planner import Plan, plan_change_set
from app.landscape import Landscape, save_table
from app.models import ChangeOp, Investigation, RowDiff
from app.store import Store

_OPS = TypeAdapter(list[ChangeOp])


class ApplyError(RuntimeError):
    """The fix can't be applied or rolled back."""


class Applier:
    """Writes approved change sets to one landscape directory."""

    def __init__(self, landscape_root: Path, protected_root: Path) -> None:
        if landscape_root.resolve() == protected_root.resolve():
            raise ApplyError("refusing to write to the pristine landscape in data/")
        self.root = landscape_root
        self.ls = Landscape(landscape_root)

    def _write(self, plan: Plan) -> None:
        """Write every changed table; if one write fails, restore the ones already written."""
        originals: dict[Path, bytes] = {}
        try:
            for table in plan.tables.values():
                path = self.root / table.folder / f"{table.name}.json"
                originals[path] = path.read_bytes()
                save_table(self.root, table)
        except OSError as exc:
            for path, content in originals.items():
                path.write_bytes(content)
            raise ApplyError(f"write failed, nothing changed: {exc}") from exc

    def apply_proposal(self, store: Store, proposal_id: int, actor: str) -> list[dict[str, Any]]:
        """Apply the proposal's change set if, and only if, its stored decision is approve."""
        proposal = store.get_proposal(proposal_id)
        if proposal is None:
            raise ApplyError(f"proposal {proposal_id} not found")
        if store.latest_decision(proposal_id) != "approve":
            raise ApplyError("proposal is not approved")
        if proposal["application"] is not None:
            raise ApplyError("proposal was already applied")
        inv = Investigation.model_validate(proposal["investigation"])
        if inv.diagnosis.escalate or inv.diagnosis.proposed_fix is None:
            raise ApplyError("escalated proposals have no fix to apply")
        try:
            plan = plan_change_set(inv.diagnosis.proposed_fix.change_set, self.ls)
        except ValueError as exc:
            raise ApplyError(f"change set no longer applies: {exc}") from exc
        diff = [d.model_dump() for d in plan.diffs]
        rollback = [op.model_dump() for op in plan.rollback]
        store.save_plan(proposal_id, {"diffs": diff, "rollback": rollback})  # before any write
        self._write(plan)
        store.add_application(proposal_id, diff, rollback, actor)
        return diff

    def rollback_proposal(self, store: Store, proposal_id: int) -> list[dict[str, Any]]:
        """Undo an applied proposal using its stored rollback plan."""
        proposal = store.get_proposal(proposal_id)
        if proposal is None:
            raise ApplyError(f"proposal {proposal_id} not found")
        app = proposal["application"]
        if app is None:
            raise ApplyError("proposal was never applied")
        if app["rolled_back_at"]:
            raise ApplyError("proposal was already rolled back")
        self._check_no_drift([RowDiff.model_validate(d) for d in app["diff"]])
        try:
            plan = plan_change_set(_OPS.validate_python(app["rollback"]), self.ls)
        except ValueError as exc:
            raise ApplyError(f"rollback plan no longer applies: {exc}") from exc
        self._write(plan)
        return [d.model_dump() for d in plan.diffs]

    def _check_no_drift(self, diffs: list[RowDiff]) -> None:
        for d in diffs:
            table = self.ls.load_table(d.table)
            key = table.key_of(d.after) if d.after is not None else d.key
            current = table.find(key)
            if current != d.after:
                raise ApplyError(
                    f"{d.table} {key} changed after the fix was applied; roll back by hand"
                )
