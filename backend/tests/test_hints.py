"""TOOL_HINTS: a lookup that finds nothing names near misses, as a note only."""

from __future__ import annotations

import pytest

from app.agent.hints import nearest_keys, similarity
from app.agent.tools import ToolBox

from .conftest import SOURCE_LANDSCAPE


@pytest.fixture()
def hinted() -> ToolBox:
    return ToolBox(SOURCE_LANDSCAPE, hints=True)


def test_hints_are_off_by_default(tools: ToolBox) -> None:
    r = tools.get_job_log("MONTH_END_CLOSING_BATCH", "2026-11-28")
    assert "Jobs with a log" not in (r.note or "")


def test_job_hint_lists_jobs_that_ran_that_day(hinted: ToolBox) -> None:
    r = hinted.get_job_log("MONTH_END_CLOSING_BATCH", "2026-11-28")
    note = r.note or ""
    assert "Jobs with a log on 2026-11-28" in note and "ZFI_PERIOD_CLOSE" in note
    assert "cancelled" in note and "step user" in note
    # The job's own TBTCP rows would be records; an unknown job has none, and the hint adds none.
    assert r.records == []


def test_job_hint_names_similar_jobs(hinted: ToolBox) -> None:
    note = hinted.get_job_log("ZFI_PERIOD_CLOSING", "2026-11-27").note or ""
    assert "Similar job names: ZFI_PERIOD_CLOSE" in note and "2026-11-28" in note


def test_config_hint_gives_key_fields_and_nearest_keys(hinted: ToolBox) -> None:
    r = hinted.lookup_config("T001K", {"LAND1": "IN", "ORT01": "1100"})
    assert r.records == []  # still no citable record for a partial key
    assert "Key fields of T001K: BWKEY" in (r.note or "")
    full = hinted.lookup_config("T001K", {"BWKEY": "1101"})
    assert [x.id for x in full.records] == ["config:T001K/BWKEY=1101#absent"]  # unchanged rule
    assert "Nearest existing keys" in (full.note or "")


def test_user_and_master_data_hints(hinted: ToolBox) -> None:
    u = hinted.get_user_authorizations("BATCH_M")
    assert [x.id for x in u.records] == ["auth:USR02/BNAME=BATCH_M#absent"]
    assert "BATCH_MM" in (u.note or "")
    m = hinted.get_master_data("vendor", "10051")
    assert len(m.records) == 1 and m.records[0].id.endswith("#absent")
    assert "100512" in (m.note or "")


def test_org_hint_names_missing_key_fields(hinted: ToolBox) -> None:
    r = hinted.get_master_data("customer", "200017", {"VKORG": "9999"})
    assert not any(x.id.endswith("#absent") for x in r.records)
    assert "also give" in (r.note or "") and "VTWEG" in (r.note or "")


def test_idoc_hint_lists_nearest_idocs(hinted: ToolBox) -> None:
    r = hinted.get_idoc_status("4710")
    assert r.records == [] and "Nearest IDoc numbers" in (r.note or "")


def test_no_hint_ever_resolves_as_evidence(hinted: ToolBox) -> None:
    for r in [
        hinted.get_job_log("NOPE", "2026-11-28"),
        hinted.lookup_config("T001K", {"LAND1": "XX"}),
        hinted.get_idoc_status("1"),
    ]:
        assert all(hinted.resolve(x.id) is not None for x in r.records)
        assert "can't be cited" in (r.note or "")


def test_similarity_and_nearest_keys(tools: ToolBox) -> None:
    assert similarity("ZFI_PERIOD", "ZFI_PERIOD_CLOSE") >= 0.8
    near = nearest_keys(tools.ls.load_table("T001W"), {"WERKS": "1101"})
    assert near and near[0].startswith("WERKS=110")
