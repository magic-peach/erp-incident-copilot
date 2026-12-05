"""Access to the mock SAP landscape on disk, and the evidence-ID scheme.

Tables are JSON files: ``{"table", "description", "key", "rows"}`` under
``config/``, ``auth/``, ``master/`` and ``idoc/``. The read helpers here are used
by the read-only tools; only ``fixes/applier.py`` calls ``save_table``.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Folder -> evidence ID prefix.
TABLE_FOLDERS: dict[str, str] = {"config": "config", "auth": "auth", "master": "md", "idoc": "idoc"}


@dataclass
class Table:
    """One table loaded from disk."""

    name: str
    folder: str
    description: str
    key: list[str]
    rows: list[dict[str, Any]]

    @property
    def prefix(self) -> str:
        return TABLE_FOLDERS[self.folder]

    def find(self, key: dict[str, str]) -> dict[str, Any] | None:
        """Return the row whose key fields equal ``key``, or None."""
        for row in self.rows:
            if all(str(row.get(k, "")) == str(v) for k, v in key.items()):
                return row
        return None

    def key_of(self, row: dict[str, Any]) -> dict[str, str]:
        return {k: str(row.get(k, "")) for k in self.key}


def object_key(table: str, key: dict[str, str]) -> str:
    """Canonical object name: ``TABLE/K1=V1,K2=V2`` with keys sorted."""
    return f"{table}/" + ",".join(f"{k}={key[k]}" for k in sorted(key))


def row_evidence_id(prefix: str, table: str, key: dict[str, str]) -> str:
    return f"{prefix}:{object_key(table, key)}"


def absent_evidence_id(prefix: str, table: str, key: dict[str, str]) -> str:
    return f"{prefix}:{object_key(table, key)}#absent"


def parse_object_key(obj: str) -> tuple[str, dict[str, str]]:
    """Inverse of ``object_key``. Raises ValueError on malformed input."""
    table, _, rest = obj.partition("/")
    if not table or not rest:
        raise ValueError(f"not an object key: {obj!r}")
    pairs: dict[str, str] = {}
    for part in rest.split(","):
        k, sep, v = part.partition("=")
        if not sep:
            raise ValueError(f"not an object key: {obj!r}")
        pairs[k.strip()] = v.strip()
    return table.strip(), pairs


class Landscape:
    """Read access to one landscape directory (the pristine copy or the runtime copy)."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def table_path(self, name: str) -> Path | None:
        for folder in TABLE_FOLDERS:
            p = self.root / folder / f"{name}.json"
            if p.is_file():
                return p
        return None

    def tables_in(self, folder: str) -> list[str]:
        return sorted(p.stem for p in (self.root / folder).glob("*.json") if p.stem.isupper())

    def load_table(self, name: str) -> Table:
        """Load a table by name. Raises KeyError if no folder holds it."""
        path = self.table_path(name)
        if path is None:
            raise KeyError(name)
        raw = json.loads(path.read_text())
        return Table(
            name=raw["table"],
            folder=path.parent.name,
            description=raw.get("description", ""),
            key=list(raw["key"]),
            rows=list(raw["rows"]),
        )

    def read_json(self, relative: str) -> Any:
        return json.loads((self.root / relative).read_text())

    def read_lines(self, relative: str) -> list[str] | None:
        path = self.root / relative
        if not path.is_file():
            return None
        return path.read_text().splitlines()


def save_table(root: Path, table: Table) -> None:
    """Write a table back to disk. Only the applier may call this, on the runtime copy."""
    path = root / table.folder / f"{table.name}.json"
    payload = {
        "table": table.name,
        "description": table.description,
        "key": table.key,
        "rows": table.rows,
    }
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    tmp.replace(path)


def reset_runtime_copy(source: Path, target: Path) -> None:
    """Replace the runtime landscape with a fresh copy of the pristine one."""
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(source, target)
