"""Tests for the read-only investigation tools."""

from __future__ import annotations

import hashlib
from pathlib import Path

from app.agent.tools import ToolBox, parse_date_range


def _ids(result) -> list[str]:  # type: ignore[no-untyped-def]
    return [r.id for r in result.records]


def test_parse_date_range() -> None:
    assert str(parse_date_range("2026-11-28")[0]) == "2026-11-28"
    start, end = parse_date_range("2026-11-29..2026-11-25")
    assert (str(start), str(end)) == ("2026-11-25", "2026-11-29")
    # Models sometimes copy the bracket notation from a signature.
    assert str(parse_date_range("2026-11-01[..2026-11-30]")[1]) == "2026-11-30"


def test_get_job_log_returns_lines_and_step(tools: ToolBox) -> None:
    r = tools.get_job_log("zfi_period_close", "2026-11-28")
    assert "log:SM37/ZFI_PERIOD_CLOSE/2026-11-28#L3" in _ids(r)
    assert any("does not exist" in x.text for x in r.records)
    assert "config:TBTCP/JOBNAME=ZFI_PERIOD_CLOSE,STEPCOUNT=1" in _ids(r)


def test_get_job_log_missing_date_lists_runs(tools: ToolBox) -> None:
    r = tools.get_job_log("ZFI_PERIOD_CLOSE", "2026-11-01")
    assert r.note is not None and "2026-11-28" in r.note


def test_get_short_dumps_filters_by_date_and_program(tools: ToolBox) -> None:
    r = tools.get_short_dumps("2026-11-25..2026-11-29")
    assert "dump:ST22/20261129015844-BATCH_HR" in _ids(r)
    assert "dump:ST22/20261203095230-AFERNANDES" not in _ids(r)
    only = tools.get_short_dumps("2026-11-25..2026-11-29", program="zmm_stock_report")
    assert _ids(only) == ["dump:ST22/20261126031158-BATCH_MM"]


def test_lookup_config_hit_and_absent(tools: ToolBox) -> None:
    assert _ids(tools.lookup_config("T001K", {"BWKEY": "1000"})) == ["config:T001K/BWKEY=1000"]
    absent = tools.lookup_config("t001k", {"bwkey": "1100"})
    assert _ids(absent) == ["config:T001K/BWKEY=1100#absent"]
    assert absent.records[0].data["absent"] is True


def test_lookup_config_prefix_filter(tools: ToolBox) -> None:
    r = tools.lookup_config("CDHDR", {"TABKEY": "BNAME=*"})
    assert len(r.records) >= 3
    assert all(x.data["TABNAME"] == "USR02" for x in r.records)


def test_lookup_config_unknown_table(tools: ToolBox) -> None:
    r = tools.lookup_config("MARC", {})
    assert not r.records and r.note is not None and "available" in r.note


def test_get_user_authorizations(tools: ToolBox) -> None:
    r = tools.get_user_authorizations("mpatel")
    ids = _ids(r)
    assert "auth:USR02/BNAME=MPATEL" in ids
    assert "auth:AGR_1251/AGR_NAME=Z_MM_PO_RELEASE,FIELD=FRGCO,OBJECT=M_EINK_FRG" in ids
    assert "auth:SU53/MPATEL/2026-11-30T10:08:41" in ids
    assert not any("Z_SD_" in i for i in ids)


def test_get_user_authorizations_unknown_user(tools: ToolBox) -> None:
    assert _ids(tools.get_user_authorizations("NOBODY")) == ["auth:USR02/BNAME=NOBODY#absent"]


def test_get_idoc_status_pads_number(tools: ToolBox) -> None:
    r = tools.get_idoc_status("4711")
    assert _ids(r)[0] == "idoc:0000000000004711/EDIDC"
    assert any("Partner profile" in x.text for x in r.records)
    assert tools.get_idoc_status("999").note is not None


def test_get_master_data_with_missing_org_level(tools: ToolBox) -> None:
    r = tools.get_master_data("material", "fg-310", {"WERKS": "1200"})
    ids = _ids(r)
    assert "md:MARC/MATNR=FG-310,WERKS=1100" in ids
    assert "md:MARC/MATNR=FG-310,WERKS=1200#absent" in ids


def test_get_master_data_customer_sales_area(tools: ToolBox) -> None:
    r = tools.get_master_data("customer", "300045", {"VKORG": "1000", "VTWEG": "10", "SPART": "00"})
    assert "md:KNVV/KUNNR=300045,SPART=00,VKORG=1000,VTWEG=10#absent" in _ids(r)


def test_get_master_data_bad_type_and_org(tools: ToolBox) -> None:
    assert tools.get_master_data("plant", "1000").note is not None
    bad = tools.call(
        "get_master_data", {"object_type": "vendor", "key": "100512", "org": {"WERKS": "1"}}
    )
    assert bad.note is not None and "invalid arguments" in bad.note


def test_search_logs_all_words_across_sources(tools: ToolBox) -> None:
    r = tools.search_logs("BATCH_MM locked", "2026-11-28..2026-11-29")
    sources = {x.source for x in r.records}
    assert {"SM21", "SM37"} <= sources
    idocs = tools.search_logs("200017 51", "2026-11-26")
    assert any(x.source == "EDIDS" for x in idocs.records)
    assert tools.search_logs("nothing-matches-this", "2026-11-26").note == "no matches"


def test_call_rejects_unknown_tool_and_bad_args(tools: ToolBox) -> None:
    assert "unknown tool" in (tools.call("delete_everything", {}).note or "")
    assert "invalid arguments" in (tools.call("get_job_log", {"job": "X"}).note or "")
    # A string where an object belongs (seen from llama3.1:8b on the test split).
    org = tools.call("get_master_data", {"object_type": "vendor", "key": "100512", "org": "1000"})
    assert "invalid arguments" in (org.note or "")


def test_resolve_round_trips_every_returned_id(tools: ToolBox) -> None:
    results = [
        tools.get_job_log("ZMM_STOCK_REPORT", "2026-11-26"),
        tools.get_short_dumps("2026-11-26"),
        tools.lookup_config("NRIV", {"OBJECT": "SPO_NUM"}),
        tools.get_user_authorizations("SGUPTA"),
        tools.get_idoc_status("4750"),
        tools.get_master_data("vendor", "100877"),
        tools.search_logs("SGUPTA", "2026-12-03"),
        tools.lookup_config("T001K", {"BWKEY": "1100"}),
    ]
    for result in results:
        for rec in result.records:
            resolved = tools.resolve(rec.id)
            assert resolved is not None, rec.id
            assert resolved.id == rec.id


def test_resolve_rejects_invented_ids(tools: ToolBox) -> None:
    assert tools.resolve("config:T001K/BWKEY=1000#absent") is None  # row exists
    assert tools.resolve("config:T001K/BWKEY=9999") is None
    assert tools.resolve("log:SM37/ZFI_PERIOD_CLOSE/2026-11-28#L99") is None
    assert tools.resolve("dump:ST22/nope") is None
    assert tools.resolve("nonsense") is None


def _tree_hash(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(str(p.relative_to(root)).encode())
            h.update(p.read_bytes())
            h.update(str(p.stat().st_mtime_ns).encode())
    return h.hexdigest()


def test_tools_never_write(landscape_copy: Path) -> None:
    tools = ToolBox(landscape_copy)
    before = _tree_hash(landscape_copy)
    tools.get_job_log("ZFI_PERIOD_CLOSE", "2026-11-28")
    tools.get_short_dumps("2026-11-20..2026-12-05")
    tools.lookup_config("NRIV", {})
    tools.lookup_config("T001K", {"BWKEY": "1100"})
    tools.get_user_authorizations("MPATEL")
    tools.get_idoc_status("4711")
    tools.get_master_data("customer", "300045", {"VKORG": "1000", "VTWEG": "10", "SPART": "00"})
    tools.search_logs("status 51", "2026-11-20..2026-12-05")
    tools.resolve("config:T001K/BWKEY=1100#absent")
    assert _tree_hash(landscape_copy) == before


def test_lookup_config_matches_inside_list_fields(tools: ToolBox) -> None:
    r = tools.lookup_config("E070", {"OBJECTS": "T001K/BWKEY=1100"})
    assert [x.data["TRKORR"] for x in r.records] == ["DEVK900806"]
    assert r.records[0].data["IMPORTED_PRD"] == ""


def test_schema_for_lists_key_columns_and_a_real_row(tools: ToolBox) -> None:
    schema = tools.ls.schema_for("T001K")
    assert schema.key == ["BWKEY"]
    assert {"BWKEY", "BUKRS", "BWMOD"} <= set(schema.columns)
    assert schema.example is not None and schema.example["BWKEY"] in {
        r["BWKEY"] for r in tools.ls.load_table("T001K").rows
    }
    assert "key fields BWKEY" in schema.render()


def test_writable_tables_exclude_history_and_logs(tools: ToolBox) -> None:
    from app.fixes.planner import writable_tables

    names = writable_tables(tools.ls)
    assert "T001K" in names and "AGR_1251" in names and "MARC" in names
    assert not {"CDHDR", "E070", "EDIDC", "EDIDS"} & set(names)


def test_only_a_full_key_lookup_proves_a_row_is_missing(tools: ToolBox) -> None:
    partial = tools.lookup_config("T001K", {"LAND1": "IN", "ORT01": "1100"})
    assert partial.records == [] and "full key of T001K: BWKEY" in (partial.note or "")
    full = tools.lookup_config("T001K", {"BWKEY": "1100"})
    assert [r.id for r in full.records] == ["config:T001K/BWKEY=1100#absent"]
    assert tools.resolve("config:T001K/LAND1=IN,ORT01=1100#absent") is None
    assert tools.resolve("config:T001K/BWKEY=1100#absent") is not None
