"""Dependency map, blast radius and the high-risk approval gate (BLAST_RADIUS=on)."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import load_settings
from app.deps import DependencyMap, Rules, blast_radius, confirmation_phrase
from app.landscape import Landscape
from app.main import create_app
from app.models import AddAuthValue, InsertRow, UpdateRow

from .conftest import REPO, SOURCE_LANDSCAPE

sys.path.insert(0, str(REPO / "data"))
from deps_map import dependency_map, validate_deps

RULES = Rules.load()


def test_the_shipped_maps_match_the_generator_and_validate() -> None:
    for root in (SOURCE_LANDSCAPE, REPO / "data" / "gen" / "landscape"):
        shipped = json.loads((root / "deps" / "dependency_map.json").read_text())
        assert shipped == dependency_map()
        assert validate_deps(root, shipped) == []


def test_validation_catches_unknown_tables_and_fields() -> None:
    bad = dependency_map(
        extra_processes=[{"id": "x", "name": "X", "tables": ["NOPE"], "role_prefixes": []}],
        extra_references=[
            {
                "from_table": "MARC",
                "from_field": "NOFIELD",
                "to_table": "T001W",
                "to_field": "WERKS",
            }
        ],
    )
    bad["references"].append(
        {"from_table": "T030", "from_field": "BWMOD", "to_table": "T001K", "to_field": "BWMOD"}
    )
    problems = validate_deps(SOURCE_LANDSCAPE, bad)
    assert any("T001K.BWMOD is not a key field" in p for p in problems)
    assert any("unknown table NOPE" in p for p in problems)
    assert any("MARC.NOFIELD" in p for p in problems)


def _radius(ops: list, root: Path = SOURCE_LANDSCAPE, rules: Rules = RULES):  # type: ignore[no-untyped-def,type-arg]
    return blast_radius(ops, Landscape(root), DependencyMap.load(root), rules, ticket_id="T-1")


def test_insert_into_a_shared_table_is_medium_and_names_what_will_resolve() -> None:
    br = _radius([InsertRow(table="T001K", key={"BWKEY": "1100"}, values={"BUKRS": "1000"})])
    assert br.level == "medium"
    assert {"record_to_report", "plan_to_produce", "inventory"} <= {p["id"] for p in br.processes}
    # Plant 1100 already points at valuation area 1100: the insert makes it resolve.
    assert br.dependent_rows == ["T001W/WERKS=1100"]
    assert br.confirmation is None


def test_changing_an_existing_row_of_a_widely_used_table_is_high() -> None:
    row = json.loads((SOURCE_LANDSCAPE / "config" / "T001W.json").read_text())["rows"][0]
    br = _radius(
        [
            UpdateRow(
                table="T001W", key={"WERKS": row["WERKS"]}, field="NAME1", old=row["NAME1"], new="x"
            )
        ]
    )
    assert br.level == "high"
    assert "processes use T001W" in br.reasons[0]
    assert br.confirmation == "APPROVE T-1"


def test_role_size_decides_the_risk_of_an_auth_change(tmp_path: Path) -> None:
    import shutil

    root = tmp_path / "landscape"
    shutil.copytree(SOURCE_LANDSCAPE, root)
    path = root / "auth" / "AGR_USERS.json"
    raw = json.loads(path.read_text())
    for n, size in ((1, 3), (2, 8), (3, 21)):
        raw["rows"] += [
            {"AGR_NAME": f"Z_TEST_{n}", "UNAME": f"U{n}_{i}", "FROM_DAT": "", "TO_DAT": ""}
            for i in range(size)
        ]
    path.write_text(json.dumps(raw))
    levels = [
        _radius(
            [AddAuthValue(role=f"Z_TEST_{n}", object="M_MSEG_BWA", field="BWART", value="101")],
            root,
        ).level
        for n in (1, 2, 3)
    ]
    assert levels == ["low", "medium", "high"]


def test_a_landscape_without_a_map_is_not_called_low(tmp_path: Path) -> None:
    br = blast_radius(
        [InsertRow(table="T001K", key={"BWKEY": "9"}, values={})],
        Landscape(SOURCE_LANDSCAPE),
        None,
        RULES,
    )
    assert br.level == "medium" and "impact is unknown" in br.reasons[0]


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    # Everything over the thresholds: T-1102's fix becomes high risk.
    strict = Rules(
        high={"update_table_processes": 0, "role_users": 0, "jobs": 0, "dependent_rows": 0},
        medium={
            "table_processes": 0,
            "role_users": 0,
            "jobs": 1,
            "interfaces": 1,
            "dependent_rows": 0,
        },
    )
    monkeypatch.setattr("app.main.Rules.load", lambda: strict)
    settings = replace(
        load_settings(), runtime_dir=tmp_path / "runtime", llm_provider="mock", blast_radius=True
    )
    return TestClient(create_app(settings))


def test_high_risk_approval_needs_the_typed_phrase_and_a_comment(client: TestClient) -> None:
    proposal = client.post("/tickets/T-1102/investigate").json()
    br = proposal["plan"]["blast_radius"]
    assert br["level"] == "high" and br["confirmation"] == confirmation_phrase("T-1102")
    pid = proposal["id"]
    assert client.get(f"/proposals/{pid}/blast-radius").json()["level"] == "high"

    url = f"/proposals/{pid}/decision"
    no_phrase = client.post(url, json={"decision": "approve", "comment": "ok"})
    assert no_phrase.status_code == 422 and "APPROVE T-1102" in no_phrase.json()["detail"]
    no_comment = client.post(url, json={"decision": "approve", "confirmation": "APPROVE T-1102"})
    assert no_comment.status_code == 422
    assert client.get(f"/proposals/{pid}").json()["status"] == "proposed"

    ok = client.post(
        url,
        json={"decision": "approve", "comment": "checked", "confirmation": "APPROVE T-1102"},
    )
    assert ok.status_code == 200 and ok.json()["status"] == "applied"
    decision = next(e for e in client.get("/audit").json() if e["action"] == "decision.approve")
    assert decision["detail"]["risk"] == "high"


def test_rejecting_needs_no_phrase(client: TestClient) -> None:
    pid = client.post("/tickets/T-1102/investigate").json()["id"]
    r = client.post(f"/proposals/{pid}/decision", json={"decision": "reject"})
    assert r.status_code == 200 and r.json()["status"] == "rejected"


def test_blast_radius_is_off_by_default(tmp_path: Path) -> None:
    settings = replace(load_settings(), runtime_dir=tmp_path / "rt", llm_provider="mock")
    client = TestClient(create_app(settings))
    proposal = client.post("/tickets/T-1102/investigate").json()
    assert "blast_radius" not in proposal["plan"]
    assert client.get(f"/proposals/{proposal['id']}/blast-radius").status_code == 404
