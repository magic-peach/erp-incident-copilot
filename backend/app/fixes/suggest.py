"""Deterministic fix suggestions drawn from the landscape itself.

Given the diagnosed object, propose up to three change sets the model may pick or
edit. Each comes from something already in the system:

- **revert**: a CDHDR change document for this object (undo an update, restore a
  deleted row from its stored old values);
- **su53**: the value the user's failed SU53 check asked for, added to the role;
- **sibling**: for a missing row, a copy of the most similar existing row;
- **majority**: for a flag that differs from almost every other row (a lock, a
  block, an inactive status), set it to the common value.

These are suggestions, not decisions: the model chooses, and the same dry run
validates whatever it returns. Every suggestion is dry-run here too, so invalid
ones are never offered.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from app.fixes.context import build_fix_context
from app.fixes.planner import check_change_set
from app.landscape import Landscape
from app.models import AddAuthValue, ChangeOp, InsertRow, UpdateRow

MAX_SUGGESTIONS = 3
_MAJORITY = 0.75
_FLAG_MAX_LEN = 4


@dataclass
class Suggestion:
    """One candidate change set, with where it came from."""

    id: str
    kind: str
    rationale: str
    change_set: list[ChangeOp] = field(default_factory=list)

    def render(self) -> str:
        ops = json.dumps([op.model_dump() for op in self.change_set], ensure_ascii=False)
        return f"{self.id} ({self.kind}): {self.rationale}\n   change_set: {ops}"


def canonical(change_set: list[ChangeOp]) -> str:
    """Order-insensitive, string-normalised form for comparing change sets."""
    items = sorted(
        json.dumps({k: _str(v) for k, v in op.model_dump().items()}, sort_keys=True)
        for op in change_set
    )
    return "|".join(items)


def _str(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: _str(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_str(x) for x in v]
    return "" if v is None else str(v)


def suggest_fixes(landscape: Landscape, obj: str) -> list[Suggestion]:
    """Up to ``MAX_SUGGESTIONS`` valid change sets for the diagnosed object ``obj``."""
    ctx = build_fix_context(landscape, obj)
    if ctx.schema is None:
        return []
    raw: list[tuple[str, str, list[ChangeOp]]] = []
    raw += _reverts(ctx.table, ctx.key, ctx.current, ctx.history)
    if ctx.table == "AGR_1251":
        raw += _su53(landscape, ctx.key, ctx.current)
    if ctx.current is None and set(ctx.key) == set(ctx.schema.key):
        raw += _siblings(ctx.table, ctx.key, ctx.related)
    elif ctx.current is not None:
        raw += _majority(landscape, ctx.table, ctx.key, ctx.current)

    out: list[Suggestion] = []
    seen: set[str] = set()
    for kind, rationale, change_set in raw:
        sig = canonical(change_set)
        if sig in seen or check_change_set(change_set, landscape):
            continue
        seen.add(sig)
        out.append(Suggestion(f"S{len(out) + 1}", kind, rationale, change_set))
        if len(out) == MAX_SUGGESTIONS:
            break
    return out


def _reverts(
    table: str,
    key: dict[str, str],
    current: dict[str, Any] | None,
    history: list[dict[str, Any]],
) -> list[tuple[str, str, list[ChangeOp]]]:
    out: list[tuple[str, str, list[ChangeOp]]] = []
    docs = [h for h in history if h.get("source") == "CDHDR"]
    for h in sorted(docs, key=lambda h: (h.get("UDATE", ""), h.get("UTIME", "")), reverse=True):
        who = f"change document {h['CHANGENR']} by {h['USERNAME']} on {h['UDATE']}"
        if h["CHNGIND"] == "U" and current is not None and h.get("FNAME"):
            if str(current.get(h["FNAME"], "")) == str(h["VALUE_NEW"]):
                op = UpdateRow(
                    table=table, key=key, field=h["FNAME"], old=h["VALUE_NEW"], new=h["VALUE_OLD"]
                )
                out.append(
                    (
                        "revert",
                        f"undo {who} ({h['FNAME']} {h['VALUE_OLD']!r} -> {h['VALUE_NEW']!r})",
                        [op],
                    )
                )
        elif h["CHNGIND"] == "D" and current is None and isinstance(h.get("VALUE_OLD"), dict):
            op_i = InsertRow(table=table, key=key, values=dict(h["VALUE_OLD"]))
            out.append(("revert", f"restore the row deleted by {who}", [op_i]))
    return out


def _su53(
    landscape: Landscape, key: dict[str, str], current: dict[str, Any] | None
) -> list[tuple[str, str, list[ChangeOp]]]:
    if current is None:
        return []
    role, obj, fld = key.get("AGR_NAME", ""), key.get("OBJECT", ""), key.get("FIELD", "")
    users = {r["UNAME"] for r in landscape.load_table("AGR_USERS").rows if r["AGR_NAME"] == role}
    have = {str(v) for v in current.get("VALUES", [])}
    out: list[tuple[str, str, list[ChangeOp]]] = []
    entries = landscape.read_json("auth/su53.json")["entries"]
    for e in sorted(entries, key=lambda e: e["timestamp"], reverse=True):
        wanted = e.get("checked", {}).get(fld)
        if e["user"] in users and e["object"] == obj and wanted and str(wanted) not in have:
            op = AddAuthValue(role=role, object=obj, field=fld, value=str(wanted))
            out.append(
                (
                    "su53",
                    f"SU53 of {e['user']} at {e['timestamp']} failed on {obj} {fld}={wanted}",
                    [op],
                )
            )
    return out


def _siblings(
    table: str, key: dict[str, str], related: list[dict[str, Any]]
) -> list[tuple[str, str, list[ChangeOp]]]:
    out: list[tuple[str, str, list[ChangeOp]]] = []
    for row in related[:2]:
        values = {k: v for k, v in row.items() if k not in key}
        sibling = ",".join(f"{k}={row.get(k)}" for k in sorted(key))
        out.append(
            (
                "sibling",
                f"copy the non-key values of the similar row {table}/{sibling}",
                [InsertRow(table=table, key=key, values=values)],
            )
        )
    return out


def _majority(
    landscape: Landscape, table: str, key: dict[str, str], current: dict[str, Any]
) -> list[tuple[str, str, list[ChangeOp]]]:
    rows = [
        r
        for r in landscape.load_table(table).rows
        if any(str(r.get(k, "")) != v for k, v in key.items())
    ]
    if len(rows) < 3:
        return []
    out: list[tuple[str, str, list[ChangeOp]]] = []
    for fld, value in current.items():
        if fld in key or isinstance(value, list | dict):
            continue
        counts = Counter(
            str(r.get(fld, "")) for r in rows if not isinstance(r.get(fld), list | dict)
        )
        if not counts:
            continue
        common, n = counts.most_common(1)[0]
        if (
            common != str(value)
            and n / len(rows) >= _MAJORITY
            and len(common) <= _FLAG_MAX_LEN
            and len(str(value)) <= _FLAG_MAX_LEN
        ):
            op = UpdateRow(table=table, key=key, field=fld, old=value, new=common)
            out.append(
                ("majority", f"{n} of {len(rows)} other {table} rows have {fld}={common!r}", [op])
            )
    return out
