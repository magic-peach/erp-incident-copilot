"""Connected systems (PLAN, WMS): tools, evidence IDs, the one-system fix rule."""

from __future__ import annotations

import json

from app.agent.prompts import diagnose_prompt, plan_prompt
from app.agent.refs import References, evidence_object
from app.agent.tools import ToolBox
from app.fixes.planner import system_problems, writable_tables
from app.landscape import system_of
from app.models import InsertRow, Ticket, UpdateRow

from .conftest import REPO, SOURCE_LANDSCAPE

CROSS = REPO / "data" / "gen-phase4"


def _ticket() -> Ticket:
    return Ticket.model_validate_json((CROSS / "tickets" / "T-3001.json").read_text())


def test_cross_tools_exist_only_where_the_systems_do() -> None:
    assert "lookup_wms" not in ToolBox(SOURCE_LANDSCAPE).names
    tools = ToolBox(CROSS / "landscape")
    assert {"lookup_planning", "lookup_wms"} <= set(tools.names)
    whse = tools.call("lookup_wms", {"table": "WMS_WHSE", "filters": {"LGNUM": "100"}})
    (rec,) = whse.records
    assert rec.id == "wms:WMS_WHSE/LGNUM=100" and tools.resolve(rec.id) is not None
    assert evidence_object(rec.id) == "WMS_WHSE/LGNUM=100"
    absent = tools.call("lookup_planning", {"table": "PLAN_LOCMAP", "filters": {"LOCID": "L-X"}})
    assert absent.records[0].id == "plan:PLAN_LOCMAP/LOCID=L-X#absent"
    assert "unknown wms table" in (tools.call("lookup_wms", {"table": "T001"}).note or "")
    writable = writable_tables(tools.ls)
    assert "WMS_WHSE" in writable and "WMS_MSGLOG" not in writable


def test_prompts_mention_the_systems_only_in_a_cross_landscape() -> None:
    ticket = _ticket()
    cross, plain = ToolBox(CROSS / "landscape"), ToolBox(SOURCE_LANDSCAPE)
    assert "warehouse system WMS" in plan_prompt(ticket, [], [], 5, tools=cross.specs)
    assert "warehouse system WMS" not in plan_prompt(ticket, [], [], 5, tools=plain.specs)
    refs = References.build([], [])
    assert "S4-PRD, PLAN or WMS" in diagnose_prompt(ticket, refs, [], writable_tables(cross.ls))
    assert "PLAN or WMS" not in diagnose_prompt(ticket, refs, [], writable_tables(plain.ls))


def test_a_fix_changes_only_the_root_cause_system() -> None:
    assert system_of("WMS_QUEUE") == "WMS" and system_of("PLAN_PARAM") == "PLAN"
    assert system_of("MARC") == "S4-PRD"
    wms_fix = UpdateRow(table="WMS_QUEUE", key={"QNAME": "Q"}, field="ACTIVE", old="", new="X")
    s4_fix = InsertRow(table="MARC", key={"MATNR": "M", "WERKS": "1"}, values={})
    assert system_problems("WMS_QUEUE/QNAME=Q", [wms_fix]) == []
    (problem,) = system_problems("MARC/MATNR=M,WERKS=1", [s4_fix, wms_fix])
    assert "root cause is in system S4-PRD" in problem and "WMS_QUEUE (WMS)" in problem


def test_the_cross_set_has_ten_per_split_and_both_directions() -> None:
    splits = json.loads((REPO / "data" / "splits.json").read_text())
    assert len(splits["cross_dev"]) >= 10 and len(splits["cross_test"]) >= 10
    assert not set(splits["cross_dev"]) & set(splits["cross_test"])
    systems = {json.loads(p.read_text())["system"] for p in (CROSS / "tickets").glob("T-*.json")}
    assert {"S4-PRD", "WMS"} <= systems
