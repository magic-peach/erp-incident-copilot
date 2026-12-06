"""The outcomes dashboard: numbers from the audit log, the estimate, CSV, demo seed."""

from __future__ import annotations

import csv
import io
from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import load_settings
from app.demo_seed import FIRST_PROPOSAL, seed
from app.main import create_app
from app.outcomes import CSV_FIELDS, load_assumptions, summarize
from app.store import Store


def _client(tmp_path: Path) -> TestClient:
    settings = replace(load_settings(), runtime_dir=tmp_path / "runtime", llm_provider="mock")
    return TestClient(create_app(settings))


def test_counts_times_and_estimate_come_from_the_audit_log(tmp_path: Path) -> None:
    client = _client(tmp_path)
    pid = client.post("/tickets/T-1102/investigate").json()["id"]
    client.post(f"/proposals/{pid}/decision", json={"decision": "approve", "actor": "asha"})
    client.post(f"/proposals/{pid}/rollback", json={"actor": "asha"})
    pid2 = client.post("/tickets/T-1103/investigate").json()["id"]
    client.post(f"/proposals/{pid2}/decision", json={"decision": "reject"})

    out = client.get("/outcomes").json()
    assert out["proposals"] == 2 and out["simulated"] == 0
    assert out["outcomes"]["approved"] == 1 and out["outcomes"]["rejected"] == 1
    assert out["rolled_back"] == 1 and out["rollback_rate"] == 1.0
    assert out["median_minutes_to_proposal"] is not None
    a = load_assumptions()
    # Nothing kept: one rejected review, one rolled-back fix.
    expected = -(a["review_minutes"] + a["review_minutes"] + a["rollback_minutes_lost"]) / 60
    assert out["hours_saved_estimate"] == round(expected, 1)
    assert out["assumptions"] == a and "not a measurement" in out["estimate_note"]

    text = client.get("/outcomes.csv")
    assert text.headers["content-type"].startswith("text/csv")
    rows = list(csv.DictReader(io.StringIO(text.text)))
    assert list(rows[0]) == CSV_FIELDS
    assert [r["outcome"] for r in rows] == ["approved", "rejected"]
    assert rows[0]["rolled_back"] == "True" and rows[0]["simulated"] == "False"


def test_an_empty_log_gives_zeros_not_errors() -> None:
    out = summarize([])
    assert out["proposals"] == 0 and out["approval_rate"] is None
    assert out["hours_saved_estimate"] == 0


def test_demo_seed_is_marked_simulated_and_deterministic(tmp_path: Path) -> None:
    a, b = Store(tmp_path / "a.db"), Store(tmp_path / "b.db")
    n = seed(a, ["T-1101", "T-1102"])
    assert n == seed(b, ["T-1101", "T-1102"]) and n > 14
    entries = a.all_audit_entries()
    assert all(e["detail"]["simulated"] is True for e in entries)
    assert all(e["proposal_id"] is None or e["proposal_id"] >= FIRST_PROPOSAL for e in entries)
    out = summarize(entries)
    assert out["simulated"] == out["proposals"] == n
    assert {"email", "console"} <= set(out["by_source"])
