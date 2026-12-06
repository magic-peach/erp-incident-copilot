"""Blast radius of a change set, from the landscape's dependency map (BLAST_RADIUS=on).

For each proposed change it lists what else the change reaches: the business processes
that use the table, other rows that point at the changed row, jobs whose variant or
step user names it, inbound interfaces (partner profiles) that read it, and for an
authorization change the users holding the role. A risk level comes from the simple
rules in ``config/blast_radius.toml``; every rule that fires is listed as a reason.

It reads the landscape and ``<landscape>/deps/dependency_map.json`` (written and
validated by ``data/generate.py``); it never changes anything, and it never relaxes a
check: high risk only adds a typed confirmation before approval.
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.config import REPO_ROOT
from app.landscape import Landscape, object_key
from app.models import AddAuthValue, ChangeOp, InsertRow, UpdateRow

Level = Literal["low", "medium", "high"]
LEVELS: tuple[Level, ...] = ("low", "medium", "high")
RULES_FILE = REPO_ROOT / "config" / "blast_radius.toml"
MAX_LISTED = 25


class BlastRadius(BaseModel):
    """What a change set reaches, and how risky that makes it."""

    level: Level
    reasons: list[str] = Field(default_factory=list)
    summary: str
    objects: list[str] = Field(default_factory=list)
    systems: list[str] = Field(default_factory=list)
    processes: list[dict[str, str]] = Field(default_factory=list)
    dependent_rows: list[str] = Field(default_factory=list)
    dependent_count: int = 0
    jobs: list[str] = Field(default_factory=list)
    interfaces: list[str] = Field(default_factory=list)
    users: list[str] = Field(default_factory=list)
    roles: list[str] = Field(default_factory=list)
    confirmation: str | None = None  # the phrase to type before a high-risk approval


@dataclass(frozen=True)
class Rules:
    high: dict[str, int]
    medium: dict[str, int]

    @classmethod
    def load(cls, path: Path = RULES_FILE) -> Rules:
        raw = tomllib.loads(path.read_text())
        return cls(high=dict(raw["high"]), medium=dict(raw["medium"]))


@dataclass(frozen=True)
class DependencyMap:
    processes: list[dict[str, Any]]
    references: list[dict[str, str]]

    @classmethod
    def load(cls, landscape_root: Path) -> DependencyMap | None:
        path = landscape_root / "deps" / "dependency_map.json"
        if not path.is_file():
            return None
        raw = json.loads(path.read_text())
        return cls(processes=list(raw["processes"]), references=list(raw["references"]))

    def processes_for_table(self, table: str) -> list[dict[str, Any]]:
        return [p for p in self.processes if table in p["tables"]]

    def processes_for_role(self, role: str) -> list[dict[str, Any]]:
        return [p for p in self.processes if any(role.startswith(x) for x in p["role_prefixes"])]


def confirmation_phrase(ticket_id: str) -> str:
    return f"APPROVE {ticket_id}"


def _rows(ls: Landscape, table: str) -> list[dict[str, Any]]:
    try:
        return ls.load_table(table).rows
    except KeyError:
        return []


def _system_of(ls: Landscape, table: str) -> str:
    path = ls.table_path(table)
    folder = path.parent.name if path else ""
    return {"planning": "PLAN", "wms": "WMS"}.get(folder, "S4-PRD")


class _Acc:
    """Collects what the ops reach; de-duplicated, in first-seen order."""

    def __init__(self) -> None:
        self.objects: dict[str, None] = {}
        self.systems: dict[str, None] = {}
        self.processes: dict[str, str] = {}
        self.dependents: dict[str, None] = {}
        self.jobs: dict[str, None] = {}
        self.interfaces: dict[str, None] = {}
        self.users: dict[str, None] = {}
        self.roles: dict[str, None] = {}
        self.reasons: list[tuple[Level, str]] = []
        self.lines: list[str] = []

    def flag(self, level: Level, reason: str) -> None:
        if (level, reason) not in self.reasons:
            self.reasons.append((level, reason))


def blast_radius(
    change_set: list[ChangeOp],
    ls: Landscape,
    deps: DependencyMap | None,
    rules: Rules,
    *,
    ticket_id: str = "",
) -> BlastRadius:
    """The blast radius of ``change_set`` against the landscape ``ls`` as it is now."""
    acc = _Acc()
    if deps is None:
        acc.flag("medium", "no dependency map for this landscape, so the impact is unknown")
    for op in change_set:
        if isinstance(op, AddAuthValue):
            _auth_op(op, ls, deps, rules, acc)
        elif isinstance(op, InsertRow | UpdateRow):
            _row_op(op, ls, deps, rules, acc)
    level: Level = "low"
    for lv, _ in acc.reasons:
        if LEVELS.index(lv) > LEVELS.index(level):
            level = lv
    reasons = [r for lv, r in acc.reasons if lv == level] + [
        r for lv, r in acc.reasons if lv != level
    ]
    procs = list(acc.processes.values())
    summary = " ".join(acc.lines)
    summary += (
        f" Business processes involved: {', '.join(procs)}." if procs else " No process uses it."
    )
    summary += f" Risk: {level}" + (f" ({reasons[0]})." if reasons else ".")
    return BlastRadius(
        level=level,
        reasons=reasons,
        summary=summary.strip(),
        objects=list(acc.objects),
        systems=list(acc.systems),
        processes=[{"id": k, "name": v} for k, v in acc.processes.items()],
        dependent_rows=list(acc.dependents)[:MAX_LISTED],
        dependent_count=len(acc.dependents),
        jobs=list(acc.jobs)[:MAX_LISTED],
        interfaces=list(acc.interfaces)[:MAX_LISTED],
        users=list(acc.users)[:MAX_LISTED],
        roles=list(acc.roles)[:MAX_LISTED],
        confirmation=confirmation_phrase(ticket_id) if level == "high" and ticket_id else None,
    )


def _auth_op(
    op: AddAuthValue, ls: Landscape, deps: DependencyMap | None, rules: Rules, acc: _Acc
) -> None:
    key = {"AGR_NAME": op.role, "OBJECT": op.object, "FIELD": op.field}
    acc.objects[object_key("AGR_1251", key)] = None
    acc.systems["S4-PRD"] = None
    acc.roles[op.role] = None
    holders = [r for r in _rows(ls, "AGR_USERS") if r.get("AGR_NAME") == op.role]
    for r in holders:
        acc.users[str(r.get("UNAME"))] = None
    for p in deps.processes_for_role(op.role) if deps else []:
        acc.processes[p["id"]] = p["name"]
    n = len(holders)
    acc.lines.append(
        f"Adds {op.value} to {op.object}/{op.field} in role {op.role}, which {n} "
        f"user{'s' if n != 1 else ''} hold{'s' if n == 1 else ''}: they all gain it."
    )
    if n > rules.high["role_users"]:
        acc.flag(
            "high", f"the role is assigned to {n} users (more than {rules.high['role_users']})"
        )
    elif n > rules.medium["role_users"]:
        acc.flag(
            "medium", f"the role is assigned to {n} users (more than {rules.medium['role_users']})"
        )


def _row_op(
    op: InsertRow | UpdateRow,
    ls: Landscape,
    deps: DependencyMap | None,
    rules: Rules,
    acc: _Acc,
) -> None:
    table, key = op.table, {k: str(v) for k, v in op.key.items()}
    obj = object_key(table, key)
    acc.objects[obj] = None
    acc.systems[_system_of(ls, table)] = None
    current = ls.load_table(table).find(key) if ls.table_path(table) else None
    values: dict[str, Any] = {**(current or {}), **key}
    if isinstance(op, InsertRow):
        values.update(op.values)
        acc.lines.append(f"Adds the row {obj}.")
    else:
        values[op.field] = op.new
        acc.lines.append(f"Changes {op.field} of {obj} from {op.old!r} to {op.new!r}.")

    procs = deps.processes_for_table(table) if deps else []
    for p in procs:
        acc.processes[p["id"]] = p["name"]
    n_proc = len(procs)
    if isinstance(op, UpdateRow) and n_proc > rules.high["update_table_processes"]:
        acc.flag(
            "high",
            f"it changes an existing {table} row, and {n_proc} processes use {table} "
            f"(more than {rules.high['update_table_processes']})",
        )
    elif n_proc > rules.medium["table_processes"]:
        acc.flag("medium", f"{n_proc} processes use {table}")

    # Rows elsewhere that point at this row (for an insert: rows that will now resolve).
    dependents = 0
    for ref in deps.references if deps else []:
        if ref["to_table"] != table or ref["to_field"] not in values:
            continue
        want = str(values[ref["to_field"]])
        src = _ref_table(ls, ref["from_table"])
        for row in src[1]:
            if str(row.get(ref["from_field"], "")) == want:
                acc.dependents[object_key(ref["from_table"], src[0](row))] = None
                dependents += 1
    if dependents > rules.high["dependent_rows"]:
        acc.flag("high", f"{dependents} other rows point at the changed row")
    elif dependents > rules.medium["dependent_rows"]:
        acc.flag("medium", f"{dependents} other rows point at the changed row")

    # Jobs whose variant names a key value of the row, or that run as the changed user.
    key_values = {v for v in key.values() if v}
    variants = {
        (str(v.get("REPORT")), str(v.get("VARIANT"))): v.get("VALUES") or {}
        for v in _rows(ls, "VARID")
    }
    jobs = 0
    for step in _rows(ls, "TBTCP"):
        vals = variants.get((str(step.get("PROGNAME")), str(step.get("VARIANT"))), {})
        named = key_values & {str(x) for x in vals.values()}
        runs_as = table == "USR02" and str(step.get("AUTHCKNAM")) in key_values
        if named or runs_as:
            acc.jobs[str(step.get("JOBNAME"))] = None
            jobs += 1
    if jobs > rules.high["jobs"]:
        acc.flag("high", f"{jobs} job steps read the changed row")
    elif jobs >= rules.medium["jobs"]:
        acc.flag("medium", f"{jobs} job step{'s' if jobs != 1 else ''} read the changed row")

    # Inbound partner profiles that name the changed partner or message type.
    interfaces = 0
    for prof in _rows(ls, "EDP21"):
        if {str(prof.get("SNDPRN")), str(prof.get("MESTYP"))} & key_values:
            acc.interfaces[f"{prof.get('SNDPRN')}/{prof.get('MESTYP')}"] = None
            interfaces += 1
    if interfaces >= rules.medium["interfaces"]:
        acc.flag(
            "medium",
            f"{interfaces} inbound interface{'s' if interfaces != 1 else ''} read the changed row",
        )

    if table == "USR02":
        for r in _rows(ls, "AGR_USERS"):
            if str(r.get("UNAME")) in key_values:
                acc.roles[str(r.get("AGR_NAME"))] = None
        acc.users.update(dict.fromkeys(key_values))


def _ref_table(ls: Landscape, name: str) -> tuple[Any, list[dict[str, Any]]]:
    """(row -> key function, rows) for a referencing table; no rows if it doesn't exist."""
    try:
        t = ls.load_table(name)
    except KeyError:
        return (lambda row: {}), []
    return t.key_of, t.rows
