"""The outcomes dashboard: what happened to tickets, computed from the audit log only.

Counts and times come straight from audit entries. The one estimate, hours saved,
multiplies those counts by the assumptions in ``config/outcomes.toml``; the API returns
the assumptions with it so the console can show what the number rests on. Entries
written by ``make demo-seed`` carry ``simulated: true`` and are counted apart, so a
dashboard with seeded data says so.
"""

from __future__ import annotations

import csv
import io
import statistics
import tomllib
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from app.config import REPO_ROOT

ASSUMPTIONS_FILE = REPO_ROOT / "config" / "outcomes.toml"
CSV_FIELDS = [
    "proposal_id",
    "ticket_id",
    "source",
    "category",
    "outcome",
    "investigated_at",
    "minutes_to_proposal",
    "decided_at",
    "decided_by",
    "minutes_to_decision",
    "risk",
    "rolled_back",
    "simulated",
]


def load_assumptions(path: Path = ASSUMPTIONS_FILE) -> dict[str, float]:
    return {k: float(v) for k, v in tomllib.loads(path.read_text())["assumptions"].items()}


def _ts(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _minutes(a: str | None, b: str | None) -> float | None:
    if not a or not b:
        return None
    return round((_ts(b) - _ts(a)).total_seconds() / 60, 2)


def proposal_rows(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per proposal, oldest first, from audit entries in any order."""
    entries = sorted(entries, key=lambda e: e["id"])
    started: dict[str, dict[str, Any]] = {}
    source: dict[str, str] = {}
    rows: dict[int, dict[str, Any]] = {}
    for e in entries:
        d, tid, pid = e["detail"], e["ticket_id"], e["proposal_id"]
        sim = bool(d.get("simulated"))
        if e["action"] in ("intake.email", "intake.slack") and tid:
            source[tid] = e["action"].split(".")[1]
        elif e["action"] == "investigate.start" and tid:
            started[tid] = e
        elif e["action"] == "investigate.done" and pid is not None:
            start = started.pop(tid, None)
            rows[pid] = {
                "proposal_id": pid,
                "ticket_id": tid,
                "source": d.get("source") or source.get(tid, "console"),
                "category": d.get("category") or "unknown",
                "outcome": "escalated" if d.get("escalate") else "proposed",
                "investigated_at": e["at"],
                "minutes_to_proposal": _minutes(start["at"], e["at"]) if start else None,
                "decided_at": None,
                "decided_by": None,
                "minutes_to_decision": None,
                "risk": None,
                "rolled_back": False,
                "simulated": sim,
            }
        elif e["action"] in ("decision.approve", "decision.reject") and pid in rows:
            r = rows[pid]
            r["outcome"] = "approved" if e["action"] == "decision.approve" else "rejected"
            r["decided_at"], r["decided_by"] = e["at"], e["actor"]
            r["minutes_to_decision"] = _minutes(r["investigated_at"], e["at"])
            r["risk"] = d.get("risk")
        elif e["action"] == "apply.failed" and pid in rows:
            rows[pid]["outcome"] = "apply_failed"
        elif e["action"] == "rollback" and pid in rows:
            rows[pid]["rolled_back"] = True
    return [rows[k] for k in sorted(rows)]


def summarize(
    entries: list[dict[str, Any]], assumptions: dict[str, float] | None = None
) -> dict[str, Any]:
    a = assumptions if assumptions is not None else load_assumptions()
    rows = proposal_rows(entries)
    outcomes = Counter(r["outcome"] for r in rows)
    rolled_back = sum(r["rolled_back"] for r in rows)
    kept = sum(r["outcome"] == "approved" and not r["rolled_back"] for r in rows)
    reviewed = outcomes["approved"] + outcomes["rejected"]
    saved_minutes = (
        kept * (a["manual_minutes"] - a["review_minutes"])
        + outcomes["escalated"] * a["escalation_minutes_saved"]
        - outcomes["rejected"] * a["review_minutes"]
        - rolled_back * (a["review_minutes"] + a["rollback_minutes_lost"])
    )
    by_day: dict[str, Counter[str]] = defaultdict(Counter)
    for r in rows:
        day = r["investigated_at"][:10]
        by_day[day]["investigated"] += 1
        by_day[day][r["outcome"]] += 1
        by_day[day]["rolled_back"] += int(r["rolled_back"])
    to_proposal = [r["minutes_to_proposal"] for r in rows if r["minutes_to_proposal"] is not None]
    to_decision = [r["minutes_to_decision"] for r in rows if r["minutes_to_decision"] is not None]
    return {
        "proposals": len(rows),
        "simulated": sum(r["simulated"] for r in rows),
        "outcomes": {
            k: outcomes[k]
            for k in ("approved", "rejected", "escalated", "proposed", "apply_failed")
        },
        "rolled_back": rolled_back,
        "approval_rate": round(outcomes["approved"] / reviewed, 3) if reviewed else None,
        "rollback_rate": round(rolled_back / outcomes["approved"], 3)
        if outcomes["approved"]
        else None,
        "high_risk_approved": sum(r["risk"] == "high" for r in rows),
        "median_minutes_to_proposal": statistics.median(to_proposal) if to_proposal else None,
        "median_minutes_to_decision": statistics.median(to_decision) if to_decision else None,
        "by_category": dict(Counter(r["category"] for r in rows).most_common()),
        "by_source": dict(Counter(r["source"] for r in rows).most_common()),
        "by_day": [{"day": day, **by_day[day]} for day in sorted(by_day)],
        "hours_saved_estimate": round(saved_minutes / 60, 1),
        "assumptions": a,
        "estimate_note": (
            "Estimate, not a measurement: counts from the audit log times the assumptions in "
            "config/outcomes.toml."
        ),
    }


def to_csv(entries: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=CSV_FIELDS, lineterminator="\n")
    w.writeheader()
    for r in proposal_rows(entries):
        w.writerow(r)
    return buf.getvalue()
