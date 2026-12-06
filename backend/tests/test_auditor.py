"""The config auditor (AUDITOR=on): rules, citations, fixes, API and tickets."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agent.tools import ToolBox
from app.auditor import RULES, Auditor, audit
from app.config import load_settings
from app.fixes.planner import check_change_set
from app.landscape import Landscape
from app.main import create_app

from .conftest import REPO, SOURCE_LANDSCAPE


@pytest.mark.parametrize("root", [SOURCE_LANDSCAPE, REPO / "data" / "gen" / "landscape"])
def test_every_citation_resolves_and_every_fix_passes_the_dry_run(root: Path) -> None:
    tools = ToolBox(root)
    findings = audit(root)
    assert findings
    for f in findings:
        assert f.rule in RULES and f.citations
        for c in f.citations:
            assert tools.resolve(c) is not None, (f.id, c)
        if f.fix is not None:
            assert check_change_set(f.fix.change_set, Landscape(root)) == []
    assert len({f.id for f in findings}) == len(findings)


def test_the_legacy_landscape_findings() -> None:
    by_rule = {(f.rule, f.object) for f in audit(SOURCE_LANDSCAPE)}
    assert ("inactive_partner", "EDPP1/PARNUM=BANK_NB01,PARTYP=B") in by_rule
    assert ("locked_job_user", "USR02/BNAME=BATCH_MM") in by_rule
    assert ("qas_drift", "E070/TRKORR=DEVK900806") in by_rule
    assert ("sod", "USR02/BNAME=MPATEL") in by_rule
    # Imported to PRD, so not drift.
    assert not any(o == "E070/TRKORR=DEVK900791" for _, o in by_rule)


def test_rules_can_run_alone() -> None:
    only = Auditor(Landscape(SOURCE_LANDSCAPE)).run({"number_range"})
    assert only and {f.rule for f in only} == {"number_range"}


def _client(tmp_path: Path, on: bool = True) -> TestClient:
    settings = replace(
        load_settings(), runtime_dir=tmp_path / "runtime", llm_provider="mock", auditor=on
    )
    return TestClient(create_app(settings))


def test_findings_api_and_one_click_ticket(tmp_path: Path) -> None:
    client = _client(tmp_path)
    findings = client.get("/auditor/findings").json()
    f = next(x for x in findings if x["rule"] == "locked_job_user")
    assert f["ticket_id"] is None and f["fix"] is not None
    t = client.post(f"/auditor/findings/{f['id']}/ticket").json()
    assert t["id"] == "T-8001" and t["source"] == "auditor" and f["id"] in t["description"]
    # The same finding never makes a second ticket.
    assert client.post(f"/auditor/findings/{f['id']}/ticket").json()["id"] == "T-8001"
    again = {x["id"]: x for x in client.get("/auditor/findings").json()}
    assert again[f["id"]]["ticket_id"] == "T-8001"
    listed = {x["id"]: x for x in client.get("/tickets").json()}
    assert listed["T-8001"]["source"] == "auditor"
    created = [e for e in client.get("/audit").json() if e["action"] == "ticket.created"]
    assert created[0]["detail"]["finding"] == f["id"]
    # It is investigated like any other ticket, and survives a restart.
    assert client.post("/tickets/T-8001/investigate").status_code == 200
    assert _client(tmp_path).get("/tickets/T-8001").json()["source"] == "auditor"
    assert client.post("/auditor/findings/AUD-NOPE/ticket").status_code == 404


def test_auditor_is_off_by_default(tmp_path: Path) -> None:
    client = _client(tmp_path, on=False)
    assert client.get("/auditor/findings").status_code == 404
