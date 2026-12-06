"""SQLite persistence: proposals, decisions, applications, the audit log and approved fixes.

The audit log is append-only: SQLite triggers reject UPDATE and DELETE on it.
``fix_library`` keeps every approved fix with its category, object and table so a
future "similar past fix" lookup (and a context graph) can query it.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.landscape import parse_object_key
from app.models import Investigation, Ticket

SCHEMA = """
CREATE TABLE IF NOT EXISTS proposals (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id     TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    status        TEXT NOT NULL,
    investigation TEXT NOT NULL,
    plan          TEXT,
    plan_error    TEXT
);
CREATE INDEX IF NOT EXISTS proposals_ticket ON proposals(ticket_id);

CREATE TABLE IF NOT EXISTS decisions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    proposal_id INTEGER NOT NULL REFERENCES proposals(id),
    decision    TEXT NOT NULL CHECK (decision IN ('approve', 'reject')),
    comment     TEXT NOT NULL,
    actor       TEXT NOT NULL,
    at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS applications (
    proposal_id    INTEGER PRIMARY KEY REFERENCES proposals(id),
    diff           TEXT NOT NULL,
    rollback       TEXT NOT NULL,
    applied_at     TEXT NOT NULL,
    applied_by     TEXT NOT NULL,
    rolled_back_at TEXT,
    rolled_back_by TEXT
);

CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          TEXT NOT NULL,
    actor       TEXT NOT NULL,
    action      TEXT NOT NULL,
    ticket_id   TEXT,
    proposal_id INTEGER,
    detail      TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;

CREATE TABLE IF NOT EXISTS fix_library (
    proposal_id       INTEGER PRIMARY KEY REFERENCES proposals(id),
    ticket_id         TEXT NOT NULL,
    category          TEXT NOT NULL,
    root_cause_object TEXT,
    table_name        TEXT,
    fix_type          TEXT NOT NULL,
    change_set        TEXT NOT NULL,
    summary           TEXT NOT NULL,
    approved_at       TEXT NOT NULL,
    rolled_back       INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS fix_library_lookup ON fix_library(category, table_name);

-- Tickets created at runtime (config auditor, email or Slack intake). Shipped tickets
-- stay files in data/; these get ids from T-8001 up so they never clash.
CREATE TABLE IF NOT EXISTS runtime_tickets (
    id         TEXT PRIMARY KEY,
    source     TEXT NOT NULL,
    origin     TEXT NOT NULL,
    ticket     TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Store:
    """Thin wrapper around one SQLite file. Each call opens its own connection."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    # ------------------------------------------------------------------ audit

    def audit(
        self,
        actor: str,
        action: str,
        *,
        ticket_id: str | None = None,
        proposal_id: int | None = None,
        at: str | None = None,
        **detail: Any,
    ) -> None:
        """Append one entry to the audit log (``at`` is only for ``make demo-seed``)."""
        with self._conn() as c:
            c.execute(
                "INSERT INTO audit_log (at, actor, action, ticket_id, proposal_id, detail) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    at or now(),
                    actor,
                    action,
                    ticket_id,
                    proposal_id,
                    json.dumps(detail, default=str),
                ),
            )

    # ------------------------------------------------------------------ runtime tickets

    FIRST_RUNTIME_TICKET = 8001

    def add_ticket(self, make: Any, source: str, origin: str) -> Ticket:
        """Store a new ticket; ``make(ticket_id)`` builds it once the id is allocated.

        ``origin`` identifies what it came from (a finding id, a message id), so the same
        finding or message never makes two tickets: the existing one is returned instead.
        """
        with self._conn() as c:
            row = c.execute(
                "SELECT ticket FROM runtime_tickets WHERE source = ? AND origin = ?",
                (source, origin),
            ).fetchone()
            if row is not None:
                return Ticket.model_validate_json(row["ticket"])
            n = c.execute("SELECT COUNT(*) FROM runtime_tickets").fetchone()[0]
            ticket: Ticket = make(f"T-{self.FIRST_RUNTIME_TICKET + n}")
            c.execute(
                "INSERT INTO runtime_tickets (id, source, origin, ticket, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (ticket.id, source, origin, ticket.model_dump_json(), now()),
            )
        return ticket

    def ticket_origins(self, source: str) -> dict[str, str]:
        """origin -> ticket id for the runtime tickets from ``source``."""
        with self._conn() as c:
            rows = c.execute(
                "SELECT origin, id FROM runtime_tickets WHERE source = ?", (source,)
            ).fetchall()
        return {r["origin"]: r["id"] for r in rows}

    def runtime_tickets(self) -> list[tuple[Ticket, str]]:
        with self._conn() as c:
            rows = c.execute("SELECT ticket, source FROM runtime_tickets ORDER BY id").fetchall()
        return [(Ticket.model_validate_json(r["ticket"]), r["source"]) for r in rows]

    def all_audit_entries(self) -> list[dict[str, Any]]:
        """Every audit entry, oldest first (the dashboard reads the whole log)."""
        with self._conn() as c:
            rows = c.execute("SELECT * FROM audit_log ORDER BY id").fetchall()
        return [{**dict(r), "detail": json.loads(r["detail"])} for r in rows]

    def audit_entries(self, limit: int = 500) -> list[dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [{**dict(r), "detail": json.loads(r["detail"])} for r in rows]

    # ------------------------------------------------------------------ proposals

    def add_proposal(
        self, inv: Investigation, plan: dict[str, Any] | None, plan_error: str | None
    ) -> int:
        status = "escalated" if inv.diagnosis.escalate else "proposed"
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO proposals (ticket_id, created_at, status, investigation, plan, plan_error) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    inv.ticket_id,
                    now(),
                    status,
                    inv.model_dump_json(),
                    json.dumps(plan) if plan is not None else None,
                    plan_error,
                ),
            )
            return int(cur.lastrowid or 0)

    def save_plan(self, proposal_id: int, plan: dict[str, Any]) -> None:
        """Store the diff and rollback plan computed just before applying."""
        with self._conn() as c:
            c.execute(
                "UPDATE proposals SET plan = ?, plan_error = NULL WHERE id = ?",
                (json.dumps(plan), proposal_id),
            )

    def set_status(self, proposal_id: int, status: str) -> None:
        with self._conn() as c:
            c.execute("UPDATE proposals SET status = ? WHERE id = ?", (status, proposal_id))

    def get_proposal(self, proposal_id: int) -> dict[str, Any] | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
            if row is None:
                return None
            decision = c.execute(
                "SELECT * FROM decisions WHERE proposal_id = ? ORDER BY id DESC LIMIT 1",
                (proposal_id,),
            ).fetchone()
            app = c.execute(
                "SELECT * FROM applications WHERE proposal_id = ?", (proposal_id,)
            ).fetchone()
        return {
            "id": row["id"],
            "ticket_id": row["ticket_id"],
            "created_at": row["created_at"],
            "status": row["status"],
            "investigation": json.loads(row["investigation"]),
            "plan": json.loads(row["plan"]) if row["plan"] else None,
            "plan_error": row["plan_error"],
            "decision": dict(decision) if decision else None,
            "application": (
                {
                    **dict(app),
                    "diff": json.loads(app["diff"]),
                    "rollback": json.loads(app["rollback"]),
                }
                if app
                else None
            ),
        }

    def latest_proposals(self) -> dict[str, dict[str, Any]]:
        """Latest proposal per ticket (summary fields only)."""
        with self._conn() as c:
            rows = c.execute(
                "SELECT p.* FROM proposals p JOIN (SELECT ticket_id, MAX(id) AS id FROM proposals "
                "GROUP BY ticket_id) m ON p.id = m.id"
            ).fetchall()
        out = {}
        for r in rows:
            d = json.loads(r["investigation"])["diagnosis"]
            out[r["ticket_id"]] = {
                "id": r["id"],
                "status": r["status"],
                "created_at": r["created_at"],
                "category": d["root_cause_category"],
                "confidence": d["confidence"],
                "escalate": d["escalate"],
            }
        return out

    def proposal_ids_for(self, ticket_id: str) -> list[int]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT id FROM proposals WHERE ticket_id = ? ORDER BY id DESC", (ticket_id,)
            ).fetchall()
        return [int(r["id"]) for r in rows]

    # ------------------------------------------------------------------ decisions and applications

    def add_decision(self, proposal_id: int, decision: str, comment: str, actor: str) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO decisions (proposal_id, decision, comment, actor, at) "
                "VALUES (?, ?, ?, ?, ?)",
                (proposal_id, decision, comment, actor, now()),
            )

    def latest_decision(self, proposal_id: int) -> str | None:
        with self._conn() as c:
            row = c.execute(
                "SELECT decision FROM decisions WHERE proposal_id = ? ORDER BY id DESC LIMIT 1",
                (proposal_id,),
            ).fetchone()
        return str(row["decision"]) if row else None

    def add_application(
        self,
        proposal_id: int,
        diff: list[dict[str, Any]],
        rollback: list[dict[str, Any]],
        actor: str,
    ) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO applications (proposal_id, diff, rollback, applied_at, applied_by) "
                "VALUES (?, ?, ?, ?, ?)",
                (proposal_id, json.dumps(diff), json.dumps(rollback), now(), actor),
            )

    def mark_rolled_back(self, proposal_id: int, actor: str) -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE applications SET rolled_back_at = ?, rolled_back_by = ? WHERE proposal_id = ?",
                (now(), actor, proposal_id),
            )
            c.execute(
                "UPDATE fix_library SET rolled_back = 1 WHERE proposal_id = ?", (proposal_id,)
            )

    # ------------------------------------------------------------------ fix library

    def record_approved_fix(self, proposal_id: int, inv: Investigation, summary: str) -> None:
        """Keep an approved fix so similar future tickets can find it."""
        d = inv.diagnosis
        if d.proposed_fix is None:
            raise ValueError("only proposals with a fix can be recorded")
        table = parse_object_key(d.root_cause_object)[0] if d.root_cause_object else None
        with self._conn() as c:
            c.execute(
                "INSERT INTO fix_library (proposal_id, ticket_id, category, root_cause_object, table_name, "
                "fix_type, change_set, summary, approved_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    proposal_id,
                    inv.ticket_id,
                    d.root_cause_category,
                    d.root_cause_object,
                    table,
                    d.proposed_fix.type,
                    json.dumps([op.model_dump() for op in d.proposed_fix.change_set]),
                    summary,
                    now(),
                ),
            )

    def fix_library(self) -> list[dict[str, Any]]:
        """Every recorded fix, rolled-back ones included, oldest first."""
        with self._conn() as c:
            rows = c.execute("SELECT * FROM fix_library ORDER BY proposal_id").fetchall()
        return [
            {
                **dict(r),
                "change_set": json.loads(r["change_set"]),
                "rolled_back": bool(r["rolled_back"]),
            }
            for r in rows
        ]

    def similar_fixes(
        self,
        category: str,
        table: str | None = None,
        *,
        exclude_ticket: str | None = None,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """Approved, not rolled-back fixes in the same category (and table, if given)."""
        sql = "SELECT * FROM fix_library WHERE category = ? AND rolled_back = 0"
        args: list[Any] = [category]
        if table:
            sql += " AND table_name = ?"
            args.append(table)
        if exclude_ticket:
            sql += " AND ticket_id != ?"
            args.append(exclude_ticket)
        sql += " ORDER BY approved_at DESC LIMIT ?"
        args.append(limit)
        with self._conn() as c:
            rows = c.execute(sql, args).fetchall()
        return [{**dict(r), "change_set": json.loads(r["change_set"])} for r in rows]
