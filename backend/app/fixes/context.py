"""What the fix call needs to know about the diagnosed object, read from the landscape.

The diagnosis names one object (``T001K/BWKEY=1100``). To write a change set the
model needs that table's schema, the row as it is now (or confirmation that it
doesn't exist), a few related rows to copy values from, and the change history
(CDHDR change documents, E070 transports) for that object. All of it is read-only.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from app.landscape import Landscape, TableSchema, object_key, parse_object_key

MAX_RELATED = 5


@dataclass
class FixContext:
    """Everything the fix prompt shows about the target object."""

    object: str
    table: str
    key: dict[str, str]
    schema: TableSchema | None
    current: dict[str, Any] | None
    related: list[dict[str, Any]] = field(default_factory=list)
    history: list[dict[str, Any]] = field(default_factory=list)
    problem: str | None = None

    def render(self) -> str:
        if self.problem:
            return f"Target object {self.object}: {self.problem}"
        assert self.schema is not None
        lines = [f"Target object: {self.object}", f"Schema: {self.schema.render()}"]
        if self.current is None:
            lines.append("Current row: none (the row does not exist).")
        else:
            lines.append(f"Current row: {json.dumps(self.current, ensure_ascii=False)}")
        if self.related:
            lines.append("Related rows in the same table:")
            lines += [f"- {json.dumps(r, ensure_ascii=False)}" for r in self.related]
        if self.history:
            lines.append(
                "Change history for this object (CDHDR change documents, E070 transports):"
            )
            lines += [f"- {json.dumps(h, ensure_ascii=False)}" for h in self.history]
        else:
            lines.append("Change history for this object: none found.")
        return "\n".join(lines)


def _shared(a: dict[str, str], row: dict[str, Any]) -> int:
    return sum(1 for k, v in a.items() if str(row.get(k, "")) == v)


def build_fix_context(landscape: Landscape, obj: str) -> FixContext:
    """Read the schema, current row, related rows and history for ``obj``."""
    try:
        table_name, key = parse_object_key(obj)
        table = landscape.load_table(table_name)
    except (ValueError, KeyError):
        return FixContext(
            object=obj,
            table="",
            key={},
            schema=None,
            current=None,
            problem="not a known table object, so no change can be written for it",
        )
    canonical = object_key(table.name, key)
    current = table.find(key) if set(key) == set(table.key) else None
    # Related rows: those sharing the most key values with the target (siblings).
    others = [r for r in table.rows if r is not current]
    others.sort(key=lambda r: -_shared(key, r))
    related = [dict(r) for r in others[:MAX_RELATED]]

    history: list[dict[str, Any]] = []
    tabkey = canonical.partition("/")[2]
    try:
        for r in landscape.load_table("CDHDR").rows:
            if r.get("TABNAME") == table.name and str(r.get("TABKEY")) == tabkey:
                history.append({"source": "CDHDR", **r})
        for r in landscape.load_table("E070").rows:
            if canonical in r.get("OBJECTS", []) or f"{table.name}/*" in r.get("OBJECTS", []):
                history.append({"source": "E070", **r})
    except KeyError:
        pass
    return FixContext(
        object=canonical,
        table=table.name,
        key=key,
        schema=landscape.schema_for(table.name),
        current=dict(current) if current is not None else None,
        related=related,
        history=history,
    )
