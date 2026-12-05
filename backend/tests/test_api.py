"""End-to-end API tests with the mock provider and a temporary runtime directory."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agent.providers import ProviderError
from app.config import load_settings
from app.main import create_app

from .conftest import SOURCE_LANDSCAPE


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    settings = replace(load_settings(), runtime_dir=tmp_path / "runtime", llm_provider="mock")
    return TestClient(create_app(settings))


def test_list_tickets(client: TestClient) -> None:
    tickets = client.get("/tickets").json()
    assert len(tickets) == 25
    assert all(t["proposal"] is None for t in tickets)
    assert client.get("/tickets/T-1102").json()["proposal_ids"] == []
    assert client.get("/tickets/T-9999").status_code == 404


def test_investigate_approve_apply_rollback(client: TestClient, tmp_path: Path) -> None:
    proposal = client.post("/tickets/T-1102/investigate").json()
    assert proposal["status"] == "proposed"
    d = proposal["investigation"]["diagnosis"]
    assert d["root_cause_object"] == "T001K/BWKEY=1100"
    assert proposal["plan"]["diffs"][0]["after"]["BWKEY"] == "1100"
    pool = {r["id"] for t in proposal["investigation"]["tool_results"] for r in t["records"]}
    assert {e["id"] for e in d["evidence"]} <= pool

    pid = proposal["id"]
    t001k = tmp_path / "runtime" / "landscape" / "config" / "T001K.json"
    assert not any(r["BWKEY"] == "1100" for r in json.loads(t001k.read_text())["rows"])

    applied = client.post(
        f"/proposals/{pid}/decision",
        json={"decision": "approve", "comment": "checked with FI", "actor": "asha"},
    ).json()
    assert applied["status"] == "applied" and applied["application"]["applied_by"] == "asha"
    assert any(r["BWKEY"] == "1100" for r in json.loads(t001k.read_text())["rows"])
    # The original dataset is untouched.
    assert not any(
        r["BWKEY"] == "1100"
        for r in json.loads((SOURCE_LANDSCAPE / "config" / "T001K.json").read_text())["rows"]
    )
    assert (
        client.post(f"/proposals/{pid}/decision", json={"decision": "approve"}).status_code == 409
    )

    rolled = client.post(f"/proposals/{pid}/rollback", json={"actor": "asha"}).json()
    assert rolled["status"] == "rolled_back"
    assert not any(r["BWKEY"] == "1100" for r in json.loads(t001k.read_text())["rows"])
    assert client.post(f"/proposals/{pid}/rollback").status_code == 409

    actions = [e["action"] for e in client.get("/audit").json()]
    for expected in (
        "investigate.start",
        "tool_call",
        "investigate.done",
        "decision.approve",
        "apply",
        "rollback",
    ):
        assert expected in actions
    listed = {t["id"]: t for t in client.get("/tickets").json()}
    assert listed["T-1102"]["proposal"]["status"] == "rolled_back"


def test_reject_does_not_apply(client: TestClient) -> None:
    pid = client.post("/tickets/T-1401/investigate").json()["id"]
    r = client.post(
        f"/proposals/{pid}/decision", json={"decision": "reject", "comment": "wrong plant"}
    )
    assert r.json()["status"] == "rejected" and r.json()["application"] is None
    assert client.post(f"/proposals/{pid}/rollback").status_code == 409


def test_escalated_ticket_cannot_be_approved(client: TestClient) -> None:
    proposal = client.post("/tickets/T-1502/investigate").json()
    assert proposal["status"] == "escalated" and proposal["plan"] is None
    assert "ECC-PRD" in proposal["investigation"]["diagnosis"]["escalation_reason"]
    r = client.post(f"/proposals/{proposal['id']}/decision", json={"decision": "approve"})
    assert r.status_code == 409


def test_similar_fixes_after_approval(client: TestClient) -> None:
    first = client.post("/tickets/T-1201/investigate").json()["id"]
    client.post(f"/proposals/{first}/decision", json={"decision": "approve"})
    second = client.post("/tickets/T-1202/investigate").json()["id"]
    similar = client.get(f"/proposals/{second}/similar").json()
    assert [s["ticket_id"] for s in similar] == ["T-1201"]
    assert client.get("/proposals/999/similar").status_code == 404


def test_provider_failure_returns_503(tmp_path: Path) -> None:
    def broken(_settings):  # type: ignore[no-untyped-def]
        raise ProviderError("router binary missing")

    settings = replace(load_settings(), runtime_dir=tmp_path / "rt")
    client = TestClient(create_app(settings, provider_factory=broken))
    r = client.post("/tickets/T-1102/investigate")
    assert r.status_code == 503 and "router binary missing" in r.json()["detail"]
    assert client.get("/audit").json()[0]["action"] == "investigate.failed"
