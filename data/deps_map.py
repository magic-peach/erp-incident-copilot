"""The dependency map of the synthetic landscape: which business processes use which
tables, jobs, roles and IDoc message types, and which table fields point at which.

``generate.py`` writes it to ``<landscape>/deps/dependency_map.json`` for every landscape
it produces (and for the hand-written legacy one) and validates it there. The backend's
blast-radius check (``backend/app/deps.py``) reads it; no tool shows it to the model.

All of it is invented for the demo. It is deliberately coarse: a process "uses" a whole
table, and rows are linked by field references, the way a consultant would sketch it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

# A process uses tables (all rows), runs jobs whose program starts with one of
# ``job_programs``, exchanges IDocs of ``message_types`` and is staffed by roles that
# start with one of ``role_prefixes``.
PROCESSES: list[dict[str, Any]] = [
    {
        "id": "order_to_cash",
        "name": "Order to cash",
        "tables": ["T001W", "TVAK", "A305", "KNA1", "KNVV", "MARA", "MARC", "T007A", "NRIV"],
        "job_programs": ["ZSD_"],
        "message_types": ["ORDERS", "INVOIC", "DESADV"],
        "role_prefixes": ["Z_SD_"],
    },
    {
        "id": "procure_to_pay",
        "name": "Procure to pay",
        "tables": ["LFA1", "LFB1", "T001", "T001W", "MARA", "MARC", "NRIV", "T007A"],
        "job_programs": ["ZMM_", "ZFI_PAY", "ZFI_INTERFACE"],
        "message_types": ["ORDERS", "INVOIC", "ORDRSP"],
        "role_prefixes": ["Z_MM_", "Z_FI_AP"],
    },
    {
        "id": "record_to_report",
        "name": "Record to report",
        "tables": ["T001", "T001K", "T030", "T003", "MARV", "NRIV", "CDHDR"],
        "job_programs": ["ZFI_", "ZCO_"],
        "message_types": [],
        "role_prefixes": ["Z_FI_", "Z_CO_"],
    },
    {
        "id": "plan_to_produce",
        "name": "Plan to produce",
        "tables": ["MARA", "MARC", "T001W", "T001K"],
        "job_programs": ["ZPP_", "ZMM_MRP"],
        "message_types": [],
        "role_prefixes": ["Z_PP_"],
    },
    {
        "id": "inventory",
        "name": "Inventory and warehouse",
        "tables": ["T001W", "T001K", "T030", "MARC", "MARV"],
        "job_programs": ["ZWM_", "ZMM_STOCK", "ZQM_"],
        "message_types": ["DESADV", "WMMBXY"],
        "role_prefixes": ["Z_WM_", "Z_QM_"],
    },
    {
        "id": "edi_integration",
        "name": "EDI integration",
        "tables": ["EDPP1", "EDP21", "EDIMSG", "EDIDC", "EDIDS"],
        "job_programs": [],
        "message_types": ["ORDERS", "INVOIC", "DESADV", "ORDRSP", "WMMBXY"],
        "role_prefixes": [],
    },
    {
        "id": "payroll",
        "name": "Payroll",
        "tables": ["T001"],
        "job_programs": ["ZHR_"],
        "message_types": [],
        "role_prefixes": ["Z_HR_"],
    },
    {
        "id": "access_management",
        "name": "Access management",
        "tables": ["USR02", "AGR_USERS", "AGR_1251"],
        "job_programs": [],
        "message_types": [],
        "role_prefixes": [],
    },
]

# ``from_table.from_field`` holds a value of ``to_table.to_field``: a row of ``to_table``
# has dependents wherever its value appears there. ``to_field`` must be a key field of
# ``to_table``, so a reference names one row (validated below).
REFERENCES: list[dict[str, str]] = [
    {"from_table": "MARC", "from_field": "WERKS", "to_table": "T001W", "to_field": "WERKS"},
    {"from_table": "MARC", "from_field": "MATNR", "to_table": "MARA", "to_field": "MATNR"},
    {"from_table": "T001W", "from_field": "BWKEY", "to_table": "T001K", "to_field": "BWKEY"},
    {"from_table": "T001K", "from_field": "BUKRS", "to_table": "T001", "to_field": "BUKRS"},
    {"from_table": "LFB1", "from_field": "LIFNR", "to_table": "LFA1", "to_field": "LIFNR"},
    {"from_table": "LFB1", "from_field": "BUKRS", "to_table": "T001", "to_field": "BUKRS"},
    {"from_table": "KNVV", "from_field": "KUNNR", "to_table": "KNA1", "to_field": "KUNNR"},
    {"from_table": "A305", "from_field": "KUNNR", "to_table": "KNA1", "to_field": "KUNNR"},
    {"from_table": "A305", "from_field": "MATNR", "to_table": "MARA", "to_field": "MATNR"},
    {"from_table": "EDP21", "from_field": "SNDPRN", "to_table": "EDPP1", "to_field": "PARNUM"},
    {"from_table": "EDP21", "from_field": "MESTYP", "to_table": "EDIMSG", "to_field": "MESTYP"},
    {"from_table": "EDIDC", "from_field": "SNDPRN", "to_table": "EDPP1", "to_field": "PARNUM"},
    {
        "from_table": "AGR_USERS",
        "from_field": "AGR_NAME",
        "to_table": "AGR_1251",
        "to_field": "AGR_NAME",
    },
    {"from_table": "AGR_USERS", "from_field": "UNAME", "to_table": "USR02", "to_field": "BNAME"},
    {"from_table": "TBTCP", "from_field": "AUTHCKNAM", "to_table": "USR02", "to_field": "BNAME"},
]

# The connected systems of the cross-system landscape (data/gen-cross).
CROSS_PROCESSES: list[dict[str, Any]] = [
    {
        "id": "warehouse_integration",
        "name": "Warehouse integration (WMS)",
        "tables": ["WMS_WHSE", "WMS_QUEUE", "T001W", "MARC"],
        "job_programs": [],
        "message_types": ["WMMBXY", "SHPCON"],
        "role_prefixes": ["Z_WM_"],
    },
    {
        "id": "planning_integration",
        "name": "Supply planning (PLAN)",
        "tables": ["PLAN_LOCMAP", "PLAN_PARAM", "T001W", "MARC"],
        "job_programs": [],
        "message_types": [],
        "role_prefixes": ["Z_PP_"],
    },
]
CROSS_REFERENCES: list[dict[str, str]] = [
    {"from_table": "WMS_WHSE", "from_field": "WERKS", "to_table": "T001W", "to_field": "WERKS"},
    {"from_table": "PLAN_LOCMAP", "from_field": "WERKS", "to_table": "T001W", "to_field": "WERKS"},
]

NOTE = (
    "Synthetic dependency map for the demo landscape (see data/deps_map.py). Coarse by "
    "design: processes use whole tables; rows are linked by the field references below."
)


def dependency_map(
    extra_processes: list[dict[str, Any]] | None = None,
    extra_references: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    return {
        "_note": NOTE,
        "processes": PROCESSES + (extra_processes or []),
        "references": REFERENCES + (extra_references or []),
    }


def _tables(landscape: Path) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for path in sorted(landscape.glob("*/*.json")):
        raw = json.loads(path.read_text())
        if isinstance(raw, dict) and "rows" in raw and "table" in raw:
            out[raw["table"]] = raw
    return out


def validate_deps(landscape: Path, deps: dict[str, Any]) -> list[str]:
    """Problems with ``deps`` against the tables in ``landscape``; empty if consistent.

    Every process names at least one table, every table exists, every reference names
    existing tables and a field some row actually has, points at a key field, and
    process ids are unique.
    """
    tables = _tables(landscape)
    problems: list[str] = []
    ids = [p["id"] for p in deps["processes"]]
    if len(ids) != len(set(ids)):
        problems.append("process ids are not unique")
    for p in deps["processes"]:
        if not p["tables"]:
            problems.append(f"process {p['id']} uses no table")
        for t in p["tables"]:
            if t not in tables:
                problems.append(f"process {p['id']} uses unknown table {t}")
    for r in deps["references"]:
        for side in ("from", "to"):
            t, f = r[f"{side}_table"], r[f"{side}_field"]
            if t not in tables:
                problems.append(f"reference names unknown table {t}")
            elif tables[t]["rows"] and not any(f in row for row in tables[t]["rows"]):
                problems.append(f"reference names field {t}.{f}, which no row has")
        to = tables.get(r["to_table"])
        if to is not None and r["to_field"] not in to["key"]:
            problems.append(
                f"reference target {r['to_table']}.{r['to_field']} is not a key field, so it "
                "names no single row"
            )
    return problems


def write_deps(landscape: Path, deps: dict[str, Any]) -> None:
    problems = validate_deps(landscape, deps)
    if problems:
        raise SystemExit("dependency map is inconsistent:\n" + "\n".join(problems))
    out = landscape / "deps" / "dependency_map.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(deps, indent=2) + "\n")
