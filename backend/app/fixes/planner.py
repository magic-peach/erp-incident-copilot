"""Turn a proposed change set into a validated, dry-run plan: a diff and a rollback plan.

Everything here works in memory on copies of the tables. ``applier.py`` writes the
result to disk only after a human approves it.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

from app.landscape import Landscape, Table, system_of
from app.models import (
    AddAuthValue,
    ChangeOp,
    DeleteRow,
    InsertRow,
    RemoveAuthValue,
    RowDiff,
    UpdateRow,
)

# Folders whose tables a fix may change. IDocs and logs are history, not configuration.
WRITABLE_FOLDERS = {"config", "auth", "master", "planning", "wms"}
# Records of what happened (change documents, transports) are never changed by a fix.
READ_ONLY_TABLES = {"CDHDR", "E070", "PLAN_RUNLOG", "WMS_MSGLOG"}


def writable_tables(landscape: Landscape) -> list[str]:
    """Tables a fix may change: everything in a writable folder except the history tables."""
    names = {n for folder in WRITABLE_FOLDERS for n in landscape.tables_in(folder)}
    return sorted(names - READ_ONLY_TABLES)


class ChangeSetError(ValueError):
    """The change set can't be applied to the current landscape state."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass
class Plan:
    """Result of a dry run: the changed tables, a diff per touched row, and the inverse ops."""

    tables: dict[str, Table] = field(default_factory=dict)
    diffs: list[RowDiff] = field(default_factory=list)
    rollback: list[ChangeOp] = field(default_factory=list)


def _columns(table: Table) -> set[str]:
    cols = set(table.key)
    for row in table.rows:
        cols.update(row)
    return cols


class _Simulator:
    def __init__(self, landscape: Landscape) -> None:
        self.ls = landscape
        self.plan = Plan()

    def table(self, name: str) -> Table:
        if name not in self.plan.tables:
            try:
                t = self.ls.load_table(name)
            except KeyError:
                raise ChangeSetError([f"unknown table {name}"]) from None
            if t.folder not in WRITABLE_FOLDERS or t.name in READ_ONLY_TABLES:
                raise ChangeSetError([f"table {name} is not changeable by a fix"])
            self.plan.tables[name] = copy.deepcopy(t)
        return self.plan.tables[name]

    def apply(self, op: ChangeOp) -> None:
        if isinstance(op, InsertRow):
            self._insert(op)
        elif isinstance(op, UpdateRow):
            self._update(op)
        elif isinstance(op, DeleteRow):
            self._delete(op)
        elif isinstance(op, AddAuthValue):
            self._auth(op.role, op.object, op.field, op.value, add=True)
        else:
            self._auth(op.role, op.object, op.field, op.value, add=False)

    def _check_key(self, t: Table, key: dict[str, str]) -> None:
        if set(key) != set(t.key):
            raise ChangeSetError([f"{t.name} key must be {sorted(t.key)}, got {sorted(key)}"])

    def _insert(self, op: InsertRow) -> None:
        t = self.table(op.table)
        self._check_key(t, op.key)
        if t.find(op.key) is not None:
            raise ChangeSetError([f"{op.table} row {op.key} already exists"])
        unknown = set(op.values) - _columns(t)
        if unknown:
            raise ChangeSetError([f"{op.table} has no field(s) {sorted(unknown)}"])
        clash = {k for k in op.values if k in op.key and str(op.values[k]) != op.key[k]}
        if clash:
            raise ChangeSetError([f"values contradict key fields {sorted(clash)}"])
        row: dict[str, Any] = {**op.key, **{k: v for k, v in op.values.items() if k not in op.key}}
        t.rows.append(row)
        self.plan.diffs.append(
            RowDiff(table=t.name, key=op.key, before=None, after=copy.deepcopy(row))
        )
        self.plan.rollback.insert(0, DeleteRow(table=t.name, key=op.key))

    def _update(self, op: UpdateRow) -> None:
        t = self.table(op.table)
        self._check_key(t, op.key)
        row = t.find(op.key)
        if row is None:
            raise ChangeSetError([f"{op.table} row {op.key} does not exist"])
        if op.field not in _columns(t):
            raise ChangeSetError([f"{op.table} has no field {op.field}"])
        if str(row.get(op.field, "")) != str(op.old):
            raise ChangeSetError(
                [f"{op.table} {op.key} {op.field} is {row.get(op.field)!r}, not {op.old!r}"]
            )
        before = copy.deepcopy(row)
        row[op.field] = op.new
        new_key = t.key_of(row)
        self.plan.diffs.append(
            RowDiff(table=t.name, key=op.key, before=before, after=copy.deepcopy(row))
        )
        self.plan.rollback.insert(
            0, UpdateRow(table=t.name, key=new_key, field=op.field, old=op.new, new=op.old)
        )

    def _delete(self, op: DeleteRow) -> None:
        t = self.table(op.table)
        self._check_key(t, op.key)
        row = t.find(op.key)
        if row is None:
            raise ChangeSetError([f"{op.table} row {op.key} does not exist"])
        t.rows.remove(row)
        self.plan.diffs.append(
            RowDiff(table=t.name, key=op.key, before=copy.deepcopy(row), after=None)
        )
        self.plan.rollback.insert(
            0,
            InsertRow(
                table=t.name, key=op.key, values={k: v for k, v in row.items() if k not in op.key}
            ),
        )

    def _auth(self, role: str, obj: str, fld: str, value: str, *, add: bool) -> None:
        t = self.table("AGR_1251")
        key = {"AGR_NAME": role, "OBJECT": obj, "FIELD": fld}
        row = t.find(key)
        if row is None:
            raise ChangeSetError([f"role {role} has no {obj}/{fld} entry"])
        values = list(row["VALUES"])
        if add and value in values:
            raise ChangeSetError([f"role {role} already has {obj}/{fld}={value}"])
        if not add and value not in values:
            raise ChangeSetError([f"role {role} does not have {obj}/{fld}={value}"])
        before = copy.deepcopy(row)
        row["VALUES"] = [*values, value] if add else [v for v in values if v != value]
        self.plan.diffs.append(
            RowDiff(table=t.name, key=key, before=before, after=copy.deepcopy(row))
        )
        inverse: ChangeOp = (
            RemoveAuthValue(role=role, object=obj, field=fld, value=value)
            if add
            else AddAuthValue(role=role, object=obj, field=fld, value=value)
        )
        self.plan.rollback.insert(0, inverse)


def plan_change_set(change_set: list[ChangeOp], landscape: Landscape) -> Plan:
    """Dry-run ``change_set`` against ``landscape``. Raises ChangeSetError if any op fails."""
    sim = _Simulator(landscape)
    problems: list[str] = []
    for i, op in enumerate(change_set, start=1):
        try:
            sim.apply(op)
        except ChangeSetError as exc:
            problems += [f"op {i} ({op.op}): {p}" for p in exc.problems]
    if problems:
        raise ChangeSetError(problems)
    return sim.plan


def check_change_set(change_set: list[ChangeOp], landscape: Landscape) -> list[str]:
    """Problems that would stop ``change_set`` from applying; empty if it is valid."""
    try:
        plan_change_set(change_set, landscape)
    except ChangeSetError as exc:
        return exc.problems
    return []


def op_table(op: ChangeOp) -> str:
    """The table an operation changes (authorization ops change AGR_1251)."""
    return getattr(op, "table", None) or "AGR_1251"


def system_problems(root_cause_object: str | None, change_set: list[ChangeOp]) -> list[str]:
    """A fix changes only the system the root cause is in."""
    if not root_cause_object:
        return []
    want = system_of(root_cause_object.partition("/")[0])
    wrong = sorted(
        {
            f"{op_table(op)} ({system_of(op_table(op))})"
            for op in change_set
            if system_of(op_table(op)) != want
        }
    )
    if not wrong:
        return []
    return [
        f"the root cause is in system {want}, but this fix also changes {', '.join(wrong)}: "
        f"change only {want}"
    ]
