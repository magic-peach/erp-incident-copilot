"""Tests for the change-set planner, the applier and rollback."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.fixes.applier import Applier, ApplyError
from app.fixes.planner import check_change_set, plan_change_set
from app.landscape import Landscape
from app.models import (
    AddAuthValue,
    Diagnosis,
    InsertRow,
    Investigation,
    ProposedFix,
    UpdateRow,
)
from app.store import Store

from .conftest import SOURCE_LANDSCAPE

INSERT = InsertRow(table="T001K", key={"BWKEY": "1100"}, values={"BUKRS": "1000", "BWMOD": "0001"})
AUTH = AddAuthValue(role="Z_WM_OPERATOR", object="M_MSEG_BWA", field="BWART", value="311")
UPDATE = UpdateRow(table="USR02", key={"BNAME": "BATCH_MM"}, field="UFLAG", old="64", new="0")


def _investigation(change_set: list, ticket: str = "T-1102") -> Investigation:  # type: ignore[type-arg]
    d = Diagnosis(
        ticket_id=ticket,
        root_cause="x [config:T001K/BWKEY=1100#absent].",
        root_cause_category="config",
        root_cause_object="T001K/BWKEY=1100",
        confidence=0.8,
        proposed_fix=ProposedFix(type="insert_row", description="d", change_set=change_set),
    )
    return Investigation(ticket_id=ticket, diagnosis=d, tool_results=[], llm_calls=[])


def _table(root: Path, folder: str, name: str) -> dict:  # type: ignore[type-arg]
    return json.loads((root / folder / f"{name}.json").read_text())  # type: ignore[no-any-return]


# --------------------------------------------------------------------------- planner


def test_plan_insert_update_auth_produce_diffs_and_inverse() -> None:
    plan = plan_change_set([INSERT, AUTH, UPDATE], Landscape(SOURCE_LANDSCAPE))
    assert [d.table for d in plan.diffs] == ["T001K", "AGR_1251", "USR02"]
    assert plan.diffs[0].before is None and plan.diffs[0].after == {
        "BWKEY": "1100",
        "BUKRS": "1000",
        "BWMOD": "0001",
    }
    assert "311" in plan.diffs[1].after["VALUES"]  # type: ignore[index]
    # Rollback runs in reverse order with inverse ops.
    assert [op.op for op in plan.rollback] == ["update_row", "remove_auth_value", "delete_row"]


@pytest.mark.parametrize(
    "op, message",
    [
        (InsertRow(table="T001K", key={"BWKEY": "1000"}, values={}), "already exists"),
        (InsertRow(table="T001K", key={"WRONG": "1"}, values={}), "key must be"),
        (InsertRow(table="T001K", key={"BWKEY": "9"}, values={"NOPE": "1"}), "no field"),
        (InsertRow(table="EDIDC", key={"DOCNUM": "1"}, values={}), "not changeable"),
        (InsertRow(table="ZZZ", key={"A": "1"}, values={}), "unknown table"),
        (InsertRow(table="CDHDR", key={"CHANGENR": "1"}, values={}), "not changeable"),
        (
            UpdateRow(table="USR02", key={"BNAME": "BATCH_MM"}, field="UFLAG", old="0", new="1"),
            "not '0'",
        ),
        (
            UpdateRow(table="USR02", key={"BNAME": "GHOST"}, field="UFLAG", old="0", new="1"),
            "does not exist",
        ),
        (
            AddAuthValue(role="Z_WM_OPERATOR", object="M_MSEG_BWA", field="BWART", value="101"),
            "already has",
        ),
        (AddAuthValue(role="Z_NONE", object="X", field="Y", value="1"), "has no"),
    ],
)
def test_plan_rejects_bad_ops(op, message: str) -> None:  # type: ignore[no-untyped-def]
    problems = check_change_set([op], Landscape(SOURCE_LANDSCAPE))
    assert problems and message in problems[0]


def test_proposed_fix_rejects_rollback_only_ops() -> None:
    with pytest.raises(ValueError, match="not allowed"):
        ProposedFix.model_validate(
            {
                "type": "x",
                "description": "d",
                "change_set": [{"op": "delete_row", "table": "T001K", "key": {"BWKEY": "1000"}}],
            }
        )


def test_update_of_key_field_rolls_back_with_new_key() -> None:
    op = UpdateRow(
        table="A305", key={"KNUMH": "0000041873"}, field="KNUMH", old="0000041873", new="0000099999"
    )
    plan = plan_change_set([op], Landscape(SOURCE_LANDSCAPE))
    inverse = plan.rollback[0]
    assert isinstance(inverse, UpdateRow) and inverse.key == {"KNUMH": "0000099999"}


# --------------------------------------------------------------------------- applier


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "db.sqlite")


def _approved(store: Store, change_set: list) -> int:  # type: ignore[type-arg]
    pid = store.add_proposal(_investigation(change_set), None, None)
    store.add_decision(pid, "approve", "ok", "tester")
    return pid


def test_applier_refuses_pristine_landscape() -> None:
    with pytest.raises(ApplyError, match="pristine"):
        Applier(SOURCE_LANDSCAPE, protected_root=SOURCE_LANDSCAPE)


def test_apply_requires_stored_approval(store: Store, landscape_copy: Path) -> None:
    applier = Applier(landscape_copy, protected_root=SOURCE_LANDSCAPE)
    pid = store.add_proposal(_investigation([INSERT]), None, None)
    with pytest.raises(ApplyError, match="not approved"):
        applier.apply_proposal(store, pid, "tester")
    store.add_decision(pid, "reject", "no", "tester")
    with pytest.raises(ApplyError, match="not approved"):
        applier.apply_proposal(store, pid, "tester")
    assert _table(landscape_copy, "config", "T001K") == _table(SOURCE_LANDSCAPE, "config", "T001K")


def test_apply_then_rollback_restores_files(store: Store, landscape_copy: Path) -> None:
    applier = Applier(landscape_copy, protected_root=SOURCE_LANDSCAPE)
    before = {
        n: _table(landscape_copy, f, n)
        for f, n in [("config", "T001K"), ("auth", "AGR_1251"), ("auth", "USR02")]
    }
    pid = _approved(store, [INSERT, AUTH, UPDATE])
    diff = applier.apply_proposal(store, pid, "tester")
    assert len(diff) == 3
    assert any(r["BWKEY"] == "1100" for r in _table(landscape_copy, "config", "T001K")["rows"])
    stored = store.get_proposal(pid)
    assert stored and stored["plan"]["rollback"] and stored["application"]["applied_by"] == "tester"
    with pytest.raises(ApplyError, match="already applied"):
        applier.apply_proposal(store, pid, "tester")

    applier.rollback_proposal(store, pid)
    after = {
        n: _table(landscape_copy, f, n)
        for f, n in [("config", "T001K"), ("auth", "AGR_1251"), ("auth", "USR02")]
    }
    assert after == before
    # The pristine data was never touched.
    assert _table(SOURCE_LANDSCAPE, "config", "T001K") == before["T001K"]


def test_rollback_refuses_when_rows_drifted(store: Store, landscape_copy: Path) -> None:
    applier = Applier(landscape_copy, protected_root=SOURCE_LANDSCAPE)
    pid = _approved(store, [UPDATE])
    applier.apply_proposal(store, pid, "tester")
    usr02 = _table(landscape_copy, "auth", "USR02")
    for row in usr02["rows"]:
        if row["BNAME"] == "BATCH_MM":
            row["UFLAG"] = "128"
    (landscape_copy / "auth" / "USR02.json").write_text(json.dumps(usr02))
    with pytest.raises(ApplyError, match="changed after the fix"):
        applier.rollback_proposal(store, pid)


def test_apply_fails_cleanly_when_change_set_no_longer_applies(
    store: Store, landscape_copy: Path
) -> None:
    applier = Applier(landscape_copy, protected_root=SOURCE_LANDSCAPE)
    first, second = _approved(store, [INSERT]), _approved(store, [INSERT])
    applier.apply_proposal(store, first, "tester")
    with pytest.raises(ApplyError, match="no longer applies"):
        applier.apply_proposal(store, second, "tester")
    assert store.get_proposal(second)["application"] is None  # type: ignore[index]


def test_rollback_errors(store: Store, landscape_copy: Path) -> None:
    applier = Applier(landscape_copy, protected_root=SOURCE_LANDSCAPE)
    pid = _approved(store, [INSERT])
    with pytest.raises(ApplyError, match="never applied"):
        applier.rollback_proposal(store, pid)
    applier.apply_proposal(store, pid, "tester")
    applier.rollback_proposal(store, pid)
    store.mark_rolled_back(pid, "tester")
    with pytest.raises(ApplyError, match="already rolled back"):
        applier.rollback_proposal(store, pid)


# --------------------------------------------------------------------------- store


def test_audit_log_is_append_only(store: Store) -> None:
    import sqlite3

    store.audit("tester", "something", ticket_id="T-1", detail_key=1)
    with (
        sqlite3.connect(store.path) as c,
        pytest.raises(sqlite3.IntegrityError, match="append-only"),
    ):
        c.execute("UPDATE audit_log SET actor = 'evil'")
    with (
        sqlite3.connect(store.path) as c,
        pytest.raises(sqlite3.IntegrityError, match="append-only"),
    ):
        c.execute("DELETE FROM audit_log")
    assert store.audit_entries()[0]["detail"] == {"detail_key": 1}


def test_fix_library_lookup_skips_rolled_back(store: Store) -> None:
    a = _approved(store, [INSERT])
    store.record_approved_fix(a, _investigation([INSERT], "T-1"), "first")
    b = _approved(store, [INSERT])
    store.record_approved_fix(b, _investigation([INSERT], "T-2"), "second")
    assert {f["ticket_id"] for f in store.similar_fixes("config", "T001K")} == {"T-1", "T-2"}
    store.mark_rolled_back(a, "tester")
    assert [f["ticket_id"] for f in store.similar_fixes("config", "T001K")] == ["T-2"]
    assert store.similar_fixes("config", "T001K", exclude_ticket="T-2") == []
    assert store.similar_fixes("auth") == []
