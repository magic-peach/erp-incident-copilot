"""Read-only investigation tools over the mock landscape.

Every tool returns a ``ToolResult`` whose records carry stable evidence IDs.
No tool writes anything: they only open files for reading.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from app.agent import hints
from app.landscape import (
    Landscape,
    Table,
    absent_evidence_id,
    object_key,
    parse_object_key,
    row_evidence_id,
)
from app.models import EvidenceRecord, ToolResult

MAX_RECORDS = 30
MASTER_OBJECTS: dict[str, tuple[str, str, str, list[str]]] = {
    # object_type: (general table, main key field, org-level table, org key fields)
    "material": ("MARA", "MATNR", "MARC", ["WERKS"]),
    "vendor": ("LFA1", "LIFNR", "LFB1", ["BUKRS"]),
    "customer": ("KNA1", "KUNNR", "KNVV", ["VKORG", "VTWEG", "SPART"]),
}


def parse_date_range(value: str) -> tuple[date, date]:
    """Parse ``YYYY-MM-DD`` or ``YYYY-MM-DD..YYYY-MM-DD`` into an inclusive range."""
    value = value.strip().strip("[]{}()'\" ").replace("[", "").replace("]", "")
    start_s, _, end_s = value.partition("..")
    start = date.fromisoformat(start_s.strip())
    end = date.fromisoformat(end_s.strip()) if end_s else start
    if end < start:
        start, end = end, start
    return start, end


def _days(start: date, end: date) -> list[str]:
    return [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]


def _row_text(table: Table, row: dict[str, Any]) -> str:
    fields = ", ".join(f"{k}={v}" for k, v in row.items() if k not in table.key)
    return f"{object_key(table.name, table.key_of(row))}: {fields}"


def _row_record(table: Table, row: dict[str, Any]) -> EvidenceRecord:
    return EvidenceRecord(
        id=row_evidence_id(table.prefix, table.name, table.key_of(row)),
        source=table.name,
        text=_row_text(table, row),
        data=dict(row),
    )


def _absent_record(table: Table, key: dict[str, str]) -> EvidenceRecord:
    return EvidenceRecord(
        id=absent_evidence_id(table.prefix, table.name, key),
        source=table.name,
        text=f"No row in {table.name} for {', '.join(f'{k}={v}' for k, v in sorted(key.items()))}",
        data={"absent": True, "key": key},
    )


def _value_matches(have: Any, want: str) -> bool:
    """Exact match, or prefix match when ``want`` ends with ``*``. Lists match if any item does."""
    if isinstance(have, list):
        return any(_value_matches(item, want) for item in have)
    text = str(have)
    return text.startswith(want[:-1]) if want.endswith("*") else text == want


def _matches(row: dict[str, Any], filters: dict[str, str]) -> bool:
    return all(_value_matches(row.get(field, ""), str(want)) for field, want in filters.items())


@dataclass(frozen=True)
class ToolSpec:
    """Description of a tool for the planner prompt."""

    name: str
    signature: str
    purpose: str


TOOL_SPECS: list[ToolSpec] = [
    ToolSpec(
        "get_job_log",
        "get_job_log(job_name: str, date: 'YYYY-MM-DD')",
        "SM37 job log lines for one run, plus the job's step definition (program, variant, step user).",
    ),
    ToolSpec(
        "get_short_dumps",
        "get_short_dumps(date_range: 'YYYY-MM-DD' or 'YYYY-MM-DD..YYYY-MM-DD', program: str | None)",
        "ST22 ABAP short dumps in a date range, optionally for one program.",
    ),
    ToolSpec(
        "lookup_config",
        "lookup_config(table: str, filters: {field: value})",
        "Rows of a config table (trailing * is a prefix match). If nothing matches, returns an #absent record. "
        "Tables: T001, T001W, T001K, T003, NRIV, A305, T007A, T030, MARV, VARID, TBTCP, EDP21, EDPP1, EDIMSG, "
        "TVAK, E070 (transports), CDHDR (change log: filter on TABNAME, TABKEY, USERNAME, UDATE).",
    ),
    ToolSpec(
        "get_user_authorizations",
        "get_user_authorizations(user: str)",
        "User master (USR02: lock flag UFLAG, validity GLTGB), roles, role values (AGR_1251) and the last failed check (SU53).",
    ),
    ToolSpec(
        "get_idoc_status",
        "get_idoc_status(idoc_number: str)",
        "IDoc control record (EDIDC) and all status records (EDIDS).",
    ),
    ToolSpec(
        "get_master_data",
        "get_master_data(object_type: 'material'|'vendor'|'customer', key: str, org: {field: value} | None)",
        "General and org-level master data (MARA/MARC, LFA1/LFB1, KNA1/KNVV). With org, returns an #absent record if that org level is missing.",
    ),
    ToolSpec(
        "search_logs",
        "search_logs(query: str, date_range: 'YYYY-MM-DD' or 'YYYY-MM-DD..YYYY-MM-DD')",
        "Case-insensitive search (all words must match) across SM37 job logs, SM21 system log, ST22 dumps and IDoc status texts.",
    ),
]


# Tools of the connected systems; offered only when the landscape holds those systems.
CROSS_TOOL_SPECS: list[ToolSpec] = [
    ToolSpec(
        "lookup_planning",
        "lookup_planning(table: str, filters: {field: value})",
        "Rows of a table in the planning system PLAN (IDs plan:...): PLAN_LOCMAP (planning "
        "location -> S4 plant), PLAN_PARAM (run parameters per planning area), PLAN_RUNLOG "
        "(planning run log: filter on RUNDATE YYYYMMDD or PAREA). #absent as for lookup_config.",
    ),
    ToolSpec(
        "lookup_wms",
        "lookup_wms(table: str, filters: {field: value})",
        "Rows of a table in the warehouse system WMS (IDs wms:...): WMS_WHSE (warehouse -> S4 "
        "plant), WMS_QUEUE (outbound message queues to S4), WMS_MSGLOG (WMS message log: filter "
        "on MSGDATE YYYYMMDD, QNAME or REF). #absent as for lookup_config.",
    ),
]


class ToolBox:
    """The read-only tools, bound to one landscape directory."""

    def __init__(self, landscape_root: Path, *, hints: bool = False) -> None:
        self.ls = Landscape(landscape_root)
        # TOOL_HINTS: a lookup that finds nothing adds a note naming near misses.
        self.hints = hints
        self._dispatch: dict[str, Callable[..., ToolResult]] = {
            "get_job_log": self.get_job_log,
            "get_short_dumps": self.get_short_dumps,
            "lookup_config": self.lookup_config,
            "get_user_authorizations": self.get_user_authorizations,
            "get_idoc_status": self.get_idoc_status,
            "get_master_data": self.get_master_data,
            "search_logs": self.search_logs,
        }
        if self.ls.tables_in("planning"):
            self._dispatch["lookup_planning"] = self.lookup_planning
        if self.ls.tables_in("wms"):
            self._dispatch["lookup_wms"] = self.lookup_wms

    @property
    def specs(self) -> list[ToolSpec]:
        """The tools this landscape offers, for the planner prompt."""
        return [s for s in TOOL_SPECS + CROSS_TOOL_SPECS if s.name in self._dispatch]

    @property
    def names(self) -> list[str]:
        return list(self._dispatch)

    def call(self, name: str, args: dict[str, Any]) -> ToolResult:
        """Run a tool by name. Bad names or arguments become a note, never an exception."""
        fn = self._dispatch.get(name)
        if fn is None:
            return ToolResult(
                tool=name, args=args, note=f"unknown tool; available: {', '.join(self.names)}"
            )
        try:
            return fn(**args)
        except (TypeError, ValueError, KeyError, AttributeError) as exc:
            # AttributeError: a string where a JSON object was expected (e.g. org="1000"),
            # which once crashed a whole eval run instead of becoming a note.
            return ToolResult(tool=name, args=args, note=f"invalid arguments: {exc}")

    # ------------------------------------------------------------------ tools

    def get_job_log(self, job_name: str, date: str) -> ToolResult:
        """SM37 log of one job run, plus its step definitions from TBTCP."""
        args = {"job_name": job_name, "date": date}
        job = job_name.strip().upper()
        records: list[EvidenceRecord] = []
        lines = self.ls.read_lines(f"logs/sm37/{job}/{date}.log")
        note = None
        if lines is None:
            runs = sorted(p.stem for p in (self.ls.root / "logs" / "sm37" / job).glob("*.log"))
            note = f"no log for {job} on {date}; runs on file: {', '.join(runs) or 'none'}"
            if self.hints:
                note += ". " + hints.job_hint(self.ls, job, date)
        else:
            for n, line in enumerate(lines, start=1):
                records.append(
                    EvidenceRecord(
                        id=f"log:SM37/{job}/{date}#L{n}",
                        source="SM37",
                        text=f"{job} {date} {line}",
                        data={"job": job, "date": date, "line": n},
                    )
                )
        steps = self.ls.load_table("TBTCP")
        records += [_row_record(steps, r) for r in steps.rows if r["JOBNAME"] == job]
        return ToolResult(tool="get_job_log", args=args, records=records, note=note)

    def get_short_dumps(self, date_range: str, program: str | None = None) -> ToolResult:
        """ST22 short dumps in a date range, optionally filtered by program."""
        args = {"date_range": date_range, "program": program}
        start, end = parse_date_range(date_range)
        dumps = self.ls.read_json("logs/st22/dumps.json")["dumps"]
        records = [
            EvidenceRecord(
                id=f"dump:ST22/{d['id']}",
                source="ST22",
                text=(
                    f"{d['date']} {d['time']} {d['runtime_error']} in {d['program']} "
                    f"(user {d['user']}): {d['short_text']}. {d['details']}"
                ),
                data=d,
            )
            for d in dumps
            if start <= date.fromisoformat(d["date"]) <= end
            and (program is None or d["program"].upper() == program.upper())
        ]
        return ToolResult(tool="get_short_dumps", args=args, records=records)

    def lookup_config(self, table: str, filters: dict[str, str] | None = None) -> ToolResult:
        """Rows of a config table that match all filters, or an #absent record."""
        return self._lookup("config", "lookup_config", table, filters)

    def lookup_planning(self, table: str, filters: dict[str, str] | None = None) -> ToolResult:
        """Rows of a planning-system table (PLAN), like ``lookup_config``."""
        return self._lookup("planning", "lookup_planning", table, filters)

    def lookup_wms(self, table: str, filters: dict[str, str] | None = None) -> ToolResult:
        """Rows of a warehouse-system table (WMS), like ``lookup_config``."""
        return self._lookup("wms", "lookup_wms", table, filters)

    def _lookup(
        self, folder: str, tool: str, table: str, filters: dict[str, str] | None
    ) -> ToolResult:
        filters = {k.upper(): str(v) for k, v in (filters or {}).items()}
        args = {"table": table, "filters": filters}
        name = table.strip().upper()
        if name not in self.ls.tables_in(folder):
            return ToolResult(
                tool=tool,
                args=args,
                note=f"unknown {folder} table; available: {', '.join(self.ls.tables_in(folder))}",
            )
        t = self.ls.load_table(name)
        hits = [r for r in t.rows if _matches(r, filters)]
        if not hits:
            exact = {k: v for k, v in filters.items() if not v.endswith("*")}
            hint = hints.table_hint(t, exact) if self.hints else None
            if set(exact) == set(t.key):
                return ToolResult(
                    tool=tool, args=args, records=[_absent_record(t, exact)], note=hint
                )
            # Only a lookup by the full key proves a row is missing; a filter search that finds
            # nothing names no row, so it is not citable as a missing object.
            miss = (
                f"no {name} rows match these filters. To show that a row is missing, look it "
                f"up by the full key of {name}: {', '.join(t.key)}."
            )
            return ToolResult(tool=tool, args=args, note=miss + (f" {hint}" if hint else ""))
        note = f"{len(hits)} rows, showing {MAX_RECORDS}" if len(hits) > MAX_RECORDS else None
        return ToolResult(
            tool=tool,
            args=args,
            records=[_row_record(t, r) for r in hits[:MAX_RECORDS]],
            note=note,
        )

    def get_user_authorizations(self, user: str) -> ToolResult:
        """User master, role assignments, role values and SU53 failures for one user."""
        uname = user.strip().upper()
        args = {"user": uname}
        usr02 = self.ls.load_table("USR02")
        row = usr02.find({"BNAME": uname})
        if row is None:
            return ToolResult(
                tool="get_user_authorizations",
                args=args,
                records=[_absent_record(usr02, {"BNAME": uname})],
                note=hints.table_hint(usr02, {"BNAME": uname}) if self.hints else None,
            )
        records = [_row_record(usr02, row)]
        assignments = self.ls.load_table("AGR_USERS")
        roles = [r for r in assignments.rows if r["UNAME"] == uname]
        records += [_row_record(assignments, r) for r in roles]
        values = self.ls.load_table("AGR_1251")
        role_names = {r["AGR_NAME"] for r in roles}
        records += [_row_record(values, r) for r in values.rows if r["AGR_NAME"] in role_names]
        for e in self.ls.read_json("auth/su53.json")["entries"]:
            if e["user"] == uname:
                checked = ", ".join(f"{k}={v}" for k, v in e["checked"].items())
                records.append(
                    EvidenceRecord(
                        id=f"auth:SU53/{uname}/{e['timestamp']}",
                        source="SU53",
                        text=f"{e['timestamp']} {e['tcode']}: authorization check failed for "
                        f"object {e['object']} ({checked}), rc={e['rc']}",
                        data=e,
                    )
                )
        return ToolResult(tool="get_user_authorizations", args=args, records=records)

    def get_idoc_status(self, idoc_number: str) -> ToolResult:
        """Control record and status history of one IDoc."""
        num = re.sub(r"\D", "", idoc_number).zfill(16)
        args = {"idoc_number": num}
        control = self.ls.load_table("EDIDC").find({"DOCNUM": num})
        if control is None:
            note = f"IDoc {num} not found"
            if self.hints:
                note += ". " + hints.idoc_hint(self.ls, num)
            return ToolResult(tool="get_idoc_status", args=args, note=note)
        records = [
            EvidenceRecord(
                id=f"idoc:{num}/EDIDC",
                source="EDIDC",
                text=(
                    f"IDoc {num}: {control['MESTYP']} / {control['IDOCTYP']} from partner "
                    f"{control['SNDPRN']} (type {control['SNDPRT']}), current status {control['STATUS']}"
                ),
                data=control,
            )
        ]
        for s in self.ls.load_table("EDIDS").rows:
            if s["DOCNUM"] == num:
                records.append(
                    EvidenceRecord(
                        id=f"idoc:{num}/EDIDS#{s['COUNTR']}",
                        source="EDIDS",
                        text=f"IDoc {num} {s['LOGDAT']} {s['LOGTIM']} status {s['STATUS']}: {s['STATXT']}",
                        data=s,
                    )
                )
        return ToolResult(tool="get_idoc_status", args=args, records=records)

    def get_master_data(
        self, object_type: str, key: str, org: dict[str, str] | None = None
    ) -> ToolResult:
        """General and org-level master data for a material, vendor or customer."""
        org = {k.upper(): str(v) for k, v in (org or {}).items()}
        args = {"object_type": object_type, "key": key, "org": org or None}
        spec = MASTER_OBJECTS.get(object_type.strip().lower())
        if spec is None:
            return ToolResult(
                tool="get_master_data",
                args=args,
                note=f"object_type must be one of {', '.join(MASTER_OBJECTS)}",
            )
        general_name, key_field, org_name, org_fields = spec
        k = key.strip().upper()
        general = self.ls.load_table(general_name)
        row = general.find({key_field: k})
        if row is None:
            return ToolResult(
                tool="get_master_data",
                args=args,
                records=[_absent_record(general, {key_field: k})],
                note=hints.table_hint(general, {key_field: k}) if self.hints else None,
            )
        records = [_row_record(general, row)]
        org_table = self.ls.load_table(org_name)
        org_rows = [r for r in org_table.rows if r[key_field] == k]
        records += [_row_record(org_table, r) for r in org_rows]
        if org:
            unknown = set(org) - set(org_fields)
            if unknown:
                raise ValueError(
                    f"org fields for {object_type} are {org_fields}, got {sorted(unknown)}"
                )
            if not any(_matches(r, org) for r in org_rows):
                missing = {key_field: k, **org}
                if set(missing) == set(org_table.key):
                    records.append(_absent_record(org_table, missing))
                if self.hints:
                    note = (
                        hints.org_hint(org_table, missing)
                        if set(missing) != set(org_table.key)
                        else hints.table_hint(org_table, missing)
                    )
                    return ToolResult(tool="get_master_data", args=args, records=records, note=note)
        return ToolResult(tool="get_master_data", args=args, records=records)

    def search_logs(self, query: str, date_range: str) -> ToolResult:
        """Search SM37, SM21, ST22 and IDoc status texts; every word must match."""
        args = {"query": query, "date_range": date_range}
        words = [w.lower() for w in query.split() if w.strip()]
        if not words:
            raise ValueError("query is empty")
        start, end = parse_date_range(date_range)
        hits: list[EvidenceRecord] = []

        def keep(text: str) -> bool:
            low = text.lower()
            return all(w in low for w in words)

        for day in _days(start, end):
            for n, line in enumerate(self.ls.read_lines(f"logs/sm21/{day}.log") or [], start=1):
                if keep(line):
                    hits.append(
                        EvidenceRecord(
                            id=f"log:SM21/{day}#L{n}",
                            source="SM21",
                            text=f"{day} {line}",
                            data={"date": day, "line": n},
                        )
                    )
            for job_dir in sorted((self.ls.root / "logs" / "sm37").iterdir()):
                for n, line in enumerate(
                    self.ls.read_lines(f"logs/sm37/{job_dir.name}/{day}.log") or [], start=1
                ):
                    if keep(f"{job_dir.name} {line}"):
                        hits.append(
                            EvidenceRecord(
                                id=f"log:SM37/{job_dir.name}/{day}#L{n}",
                                source="SM37",
                                text=f"{job_dir.name} {day} {line}",
                                data={"job": job_dir.name, "date": day, "line": n},
                            )
                        )
        hits += [r for r in self.get_short_dumps(date_range).records if keep(r.text)]
        controls = {c["DOCNUM"]: c for c in self.ls.load_table("EDIDC").rows}
        for s in self.ls.load_table("EDIDS").rows:
            logged = date(int(s["LOGDAT"][:4]), int(s["LOGDAT"][4:6]), int(s["LOGDAT"][6:]))
            c = controls[s["DOCNUM"]]
            text = (
                f"IDoc {s['DOCNUM']} {c['MESTYP']} {c['IDOCTYP']} partner {c['SNDPRN']} "
                f"{s['LOGDAT']} {s['LOGTIM']} status {s['STATUS']}: {s['STATXT']}"
            )
            if start <= logged <= end and keep(text):
                hits.append(
                    EvidenceRecord(
                        id=f"idoc:{s['DOCNUM']}/EDIDS#{s['COUNTR']}",
                        source="EDIDS",
                        text=text,
                        data=s,
                    )
                )
        note = f"{len(hits)} matches, showing {MAX_RECORDS}" if len(hits) > MAX_RECORDS else None
        if not hits:
            note = "no matches"
        return ToolResult(tool="search_logs", args=args, records=hits[:MAX_RECORDS], note=note)

    # ------------------------------------------------------------------ evidence lookup

    def resolve(self, evidence_id: str) -> EvidenceRecord | None:
        """Look an evidence ID up again from scratch. None if it doesn't exist.

        An ``#absent`` ID resolves only if the row is in fact missing.
        """
        try:
            return self._resolve(evidence_id)
        except (KeyError, ValueError, OSError):
            return None

    def _resolve(self, evidence_id: str) -> EvidenceRecord | None:
        prefix, _, rest = evidence_id.partition(":")
        if prefix in ("config", "auth", "md", "plan", "wms") and not rest.startswith("SU53/"):
            obj, _, frag = rest.partition("#")
            table_name, key = parse_object_key(obj)
            table = self.ls.load_table(table_name)
            row = table.find(key)
            if frag == "absent":
                # Only a full key names a row that can be missing.
                if row is not None or set(key) != set(table.key):
                    return None
                return _absent_record(table, key)
            if row is None or set(key) != set(table.key):
                return None
            return _row_record(table, row)
        if prefix == "auth":
            user = rest.split("/", 2)[1]
            hits = [r for r in self.get_user_authorizations(user).records if r.id == evidence_id]
            return hits[0] if hits else None
        if prefix == "log":
            m = re.fullmatch(r"SM37/([^/]+)/(\d{4}-\d{2}-\d{2})#L(\d+)", rest)
            if m:
                records = self.get_job_log(m[1], m[2]).records
                return next((r for r in records if r.id == evidence_id), None)
            m = re.fullmatch(r"SM21/(\d{4}-\d{2}-\d{2})#L(\d+)", rest)
            if m:
                lines = self.ls.read_lines(f"logs/sm21/{m[1]}.log") or []
                n = int(m[2])
                if 1 <= n <= len(lines):
                    return EvidenceRecord(
                        id=evidence_id,
                        source="SM21",
                        text=f"{m[1]} {lines[n - 1]}",
                        data={"date": m[1], "line": n},
                    )
            return None
        if prefix == "dump":
            dump_id = rest.removeprefix("ST22/")
            for d in self.ls.read_json("logs/st22/dumps.json")["dumps"]:
                if d["id"] == dump_id:
                    records = self.get_short_dumps(d["date"]).records
                    return next((r for r in records if r.id == evidence_id), None)
            return None
        if prefix == "idoc":
            num = rest.split("/", 1)[0]
            return next((r for r in self.get_idoc_status(num).records if r.id == evidence_id), None)
        return None
