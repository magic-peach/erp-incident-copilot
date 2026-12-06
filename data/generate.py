"""Generate the dev/test ticket sets and their landscape from templates.

    python data/generate.py            # writes data/gen/ and data/splits.json

Everything is synthetic and deterministic (fixed seed): running it twice gives
the same tickets, landscape and labels. The base landscape is a copy of the
legacy one in data/landscape (so there is realistic background noise); each
template then plants one fault with new entities (plants, users, jobs, IDocs,
partners) plus the trail an L2 consultant would follow: SM37/SM21 lines, short
dumps, SU53 checks, change documents and transports. About 20% of tickets
describe a misleading symptom (with decoy evidence that fits the wrong theory)
and about 8% can't be solved from the snapshot and should be escalated.

Every generated ticket is validated before anything is written:
- the ground-truth object exists, or is provably absent;
- the expected change set passes the same dry run the agent's fixes must pass;
- every key evidence ID resolves in the generated landscape.

Labels go to data/gen/ground_truth.json, which only eval/ may read.
"""

from __future__ import annotations

import json
import random
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "backend"))

import cross_gen  # noqa: E402
from deps_map import CROSS_PROCESSES, CROSS_REFERENCES, dependency_map, write_deps  # noqa: E402

from app.agent.tools import ToolBox  # noqa: E402
from app.fixes.planner import check_change_set  # noqa: E402
from app.landscape import object_key  # noqa: E402
from app.models import ProposedFix  # noqa: E402

SEED = 20261205
N_TICKETS = 120
LEGACY = REPO / "data" / "landscape"
OUT = REPO / "data" / "gen"
CROSS_OUT = REPO / "data" / "gen-phase4"
SPLITS = REPO / "data" / "splits.json"
SNAPSHOT = date(2026, 12, 3)
FIRST_DAY = date(2026, 11, 20)

# --------------------------------------------------------------------------- world


@dataclass
class Case:
    """One generated ticket with its labels."""

    template: str
    category: str
    title: str
    description: str
    reported_by: str
    when: datetime
    obj: str | None
    fix_type: str
    change_set: list[dict[str, Any]]
    misleading: bool = False
    escalate: bool = False
    system: str = "S4-PRD"
    priority: str = "P2"
    # Evidence that proves the cause: IDs, or (kind, date, text) markers resolved after writing.
    evidence: list[Any] = field(default_factory=list)


class World:
    """The landscape being built, plus counters for fresh, non-clashing entities."""

    def __init__(self, rng: random.Random) -> None:
        self.rng = rng
        self.tables: dict[str, dict[str, Any]] = {}
        self.folders: dict[str, str] = {}
        for path in sorted(LEGACY.glob("*/*.json")):
            raw = json.loads(path.read_text())
            if "rows" in raw:
                self.tables[raw["table"]] = raw
                self.folders[raw["table"]] = path.parent.name
        self.su53: dict[str, Any] = json.loads((LEGACY / "auth" / "su53.json").read_text())
        self.dumps: dict[str, Any] = json.loads((LEGACY / "logs/st22/dumps.json").read_text())
        self.sm21: dict[str, list[str]] = {}
        for p in sorted((LEGACY / "logs/sm21").glob("*.log")):
            self.sm21[p.stem] = p.read_text().splitlines()
        self.sm37: dict[tuple[str, str], list[str]] = {}
        for p in sorted((LEGACY / "logs/sm37").glob("*/*.log")):
            self.sm37[(p.parent.name, p.stem)] = p.read_text().splitlines()
        self.counters: dict[str, int] = {}
        self.used: set[str] = set()

    # ------------------------------------------------------------------ helpers

    def rows(self, table: str) -> list[dict[str, Any]]:
        return self.tables[table]["rows"]

    def add(self, table: str, row: dict[str, Any]) -> dict[str, Any]:
        self.rows(table).append(row)
        return row

    def find(self, table: str, **key: str) -> dict[str, Any] | None:
        for r in self.rows(table):
            if all(str(r.get(k)) == v for k, v in key.items()):
                return r
        return None

    def prefix(self, table: str) -> str:
        return {"config": "config", "auth": "auth", "master": "md", "idoc": "idoc"}[
            self.folders[table]
        ]

    def row_id(self, table: str, **key: str) -> str:
        return f"{self.prefix(table)}:{object_key(table, key)}"

    def next(self, name: str, start: int) -> int:
        self.counters[name] = self.counters.get(name, start - 1) + 1
        return self.counters[name]

    def fresh(self, make: Callable[[], str]) -> str:
        for _ in range(1000):
            value = make()
            if value not in self.used:
                self.used.add(value)
                return value
        raise RuntimeError("could not find a fresh value")

    def changenr(self) -> str:
        return f"{self.next('changenr', 780001):010d}"

    def trkorr(self) -> str:
        return f"DEVK9{self.next('trkorr', 1001):05d}"

    def docnum(self) -> str:
        return f"{self.next('docnum', 6001):016d}"

    def cdhdr(
        self,
        when: datetime,
        user: str,
        tcode: str,
        table: str,
        key: dict[str, str],
        ind: str,
        fname: str = "",
        old: Any = "",
        new: Any = "",
        note: str = "",
    ) -> str:
        nr = self.changenr()
        self.add(
            "CDHDR",
            {
                "CHANGENR": nr,
                "UDATE": when.strftime("%Y%m%d"),
                "UTIME": when.strftime("%H:%M:%S"),
                "USERNAME": user,
                "TCODE": tcode,
                "TABNAME": table,
                "TABKEY": object_key(table, key).partition("/")[2],
                "CHNGIND": ind,
                "FNAME": fname,
                "VALUE_OLD": old,
                "VALUE_NEW": new,
                "NOTE": note,
            },
        )
        return f"config:CDHDR/CHANGENR={nr}"

    def transport(
        self, text: str, user: str, when: datetime, objects: list[str], imported_prd: bool
    ) -> str:
        nr = self.trkorr()
        self.add(
            "E070",
            {
                "TRKORR": nr,
                "AS4TEXT": text,
                "AS4USER": user,
                "AS4DATE": when.strftime("%Y%m%d"),
                "OBJECTS": objects,
                "IMPORTED_QAS": (when + timedelta(days=1)).strftime("%Y%m%d"),
                "IMPORTED_PRD": (when + timedelta(days=2)).strftime("%Y%m%d")
                if imported_prd
                else "",
            },
        )
        return f"config:E070/TRKORR={nr}"

    def syslog(self, when: datetime, text: str) -> tuple[str, str, str]:
        day = when.date().isoformat()
        line = f"{when.strftime('%H:%M:%S')} {text}"
        self.sm21.setdefault(day, []).append(line)
        return ("sm21", day, line)

    def joblog(self, job: str, when: datetime, lines: list[str]) -> list[tuple[str, str, str]]:
        day = when.date().isoformat()
        stamped = [
            f"{(when + timedelta(seconds=i)).strftime('%H:%M:%S')} {t}" for i, t in enumerate(lines)
        ]
        self.sm37.setdefault((job, day), []).extend(stamped)
        return [("sm37", f"{job}/{day}", line) for line in stamped]

    def dump(
        self, when: datetime, error: str, program: str, user: str, short: str, details: str
    ) -> str:
        dump_id = f"{when.strftime('%Y%m%d%H%M%S')}-{user}"
        self.dumps["dumps"].append(
            {
                "id": dump_id,
                "date": when.date().isoformat(),
                "time": when.strftime("%H:%M:%S"),
                "runtime_error": error,
                "program": program,
                "user": user,
                "short_text": short,
                "details": details,
            }
        )
        return f"dump:ST22/{dump_id}"

    def su53_entry(
        self, user: str, when: datetime, tcode: str, obj: str, checked: dict[str, str]
    ) -> str:
        ts = when.strftime("%Y-%m-%dT%H:%M:%S")
        self.su53["entries"].append(
            {
                "user": user,
                "timestamp": ts,
                "tcode": tcode,
                "object": obj,
                "checked": checked,
                "rc": 4,
            }
        )
        return f"auth:SU53/{user}/{ts}"

    def idoc(
        self,
        mestyp: str,
        idoctyp: str,
        partner: str,
        prt: str,
        when: datetime,
        final_status: str,
        final_text: str,
    ) -> tuple[str, list[str]]:
        num = self.docnum()
        self.add(
            "EDIDC",
            {
                "DOCNUM": num,
                "MESTYP": mestyp,
                "IDOCTYP": idoctyp,
                "SNDPRN": partner,
                "SNDPRT": prt,
                "DIRECT": "2",
                "CREDAT": when.strftime("%Y%m%d"),
                "STATUS": final_status,
            },
        )
        steps = [("50", "IDoc added"), (final_status, final_text)]
        ids = [f"idoc:{num}/EDIDC"]
        for i, (st, txt) in enumerate(steps, start=1):
            t = when + timedelta(seconds=2 * i)
            self.add(
                "EDIDS",
                {
                    "DOCNUM": num,
                    "COUNTR": str(i),
                    "LOGDAT": t.strftime("%Y%m%d"),
                    "LOGTIM": t.strftime("%H:%M:%S"),
                    "STATUS": st,
                    "STATXT": txt,
                },
            )
            ids.append(f"idoc:{num}/EDIDS#{i}")
        return num, ids

    def user(
        self, kind: str = "A", cls: str = "GENERAL", uflag: str = "0", valid_to: str = "99991231"
    ) -> str:
        if kind == "B":
            name = self.fresh(
                lambda: f"BATCH_{self.rng.choice(BATCH_AREAS)}{self.rng.randint(2, 99)}"
            )
        else:
            name = self.fresh(lambda: f"{self.rng.choice(FIRST)}{self.rng.choice(LAST)}"[:12])
        if self.find("USR02", BNAME=name) is None:
            self.add(
                "USR02",
                {
                    "BNAME": name,
                    "USTYP": kind,
                    "UFLAG": uflag,
                    "GLTGV": "20200101",
                    "GLTGB": valid_to,
                    "CLASS": cls,
                },
            )
        return name

    # ------------------------------------------------------------------ write

    def write(self, root: Path) -> None:
        if root.exists():
            shutil.rmtree(root)
        land = root / "landscape"
        for name, raw in self.tables.items():
            path = land / self.folders[name] / f"{name}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n")
        (land / "auth/su53.json").write_text(json.dumps(self.su53, indent=2) + "\n")
        (land / "logs/st22").mkdir(parents=True, exist_ok=True)
        self.dumps["dumps"].sort(key=lambda d: (d["date"], d["time"]))
        (land / "logs/st22/dumps.json").write_text(json.dumps(self.dumps, indent=2) + "\n")
        for day, lines in self.sm21.items():
            p = land / "logs/sm21" / f"{day}.log"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("\n".join(sorted(lines)) + "\n")
        for (job, day), lines in self.sm37.items():
            p = land / "logs/sm37" / job / f"{day}.log"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("\n".join(lines) + "\n")

    def marker_id(self, marker: Any) -> str:
        """Turn an ID or a (kind, where, line) marker into an evidence ID, using final line order."""
        if isinstance(marker, str):
            return marker
        kind, where, line = marker
        if kind == "sm21":
            n = sorted(self.sm21[where]).index(line) + 1
            return f"log:SM21/{where}#L{n}"
        job, day = where.split("/")
        n = self.sm37[(job, day)].index(line) + 1
        return f"log:SM37/{job}/{day}#L{n}"


# --------------------------------------------------------------------------- vocabulary

FIRST = ["A", "B", "D", "G", "H", "J", "K", "L", "M", "N", "P", "R", "S", "T", "V"]
LAST = [
    "SHARMA",
    "IYER",
    "MENON",
    "BOSE",
    "GHOSH",
    "REDDY",
    "PILLAI",
    "DESAI",
    "KAPOOR",
    "JOSHI",
    "VERMA",
    "SINGH",
    "NAIDU",
    "RAO",
    "DAS",
    "MALIK",
    "SETHI",
    "KHAN",
    "DUTTA",
]
BATCH_AREAS = ["FI", "MM", "SD", "PP", "CO", "WM", "QM", "HR"]
CITIES = [
    "Nashik",
    "Indore",
    "Kochi",
    "Vadodara",
    "Nagpur",
    "Mysuru",
    "Hosur",
    "Rajkot",
    "Guntur",
    "Surat",
    "Bhopal",
    "Ludhiana",
    "Coimbatore",
    "Jaipur",
    "Raipur",
    "Madurai",
]
COMPANIES = [
    "Agro Tools",
    "Precision Castings",
    "Fluid Systems",
    "Polymers",
    "Drive Parts",
    "Packaging Co",
    "Electricals",
    "Tech Services",
    "Logistics",
    "Steel Works",
]
MATERIAL_NAMES = [
    "Gear box GB-",
    "Valve body VB-",
    "Pump housing PH-",
    "Seal kit SK-",
    "Bearing unit BU-",
    "Motor mount MM-",
    "Filter cartridge FC-",
    "Shaft SF-",
]
NOISE_SM21 = [
    "Database: connection pool size {a}/60",
    "Spool: {a} requests processed",
    "Memory: extended memory {a}% used",
    "RFC destination PLMCLNT100 responded in {a} ms",
    "Work process {a}: restarted after timeout",
    "Background processing: {a} jobs released",
]
# Authorization checks: (object, field, tcode, what the user does, value pool)
AUTH_CHECKS = [
    (
        "F_BKPF_BUK",
        "BUKRS",
        "FB60",
        "post vendor invoices for company code",
        ["2100", "2200", "3100", "3200"],
    ),
    (
        "M_BEST_WRK",
        "WERKS",
        "ME21N",
        "create purchase orders for plant",
        ["1310", "1320", "1410", "1420"],
    ),
    ("V_VBAK_AAT", "AUART", "VA01", "create sales orders of type", ["ZEX", "ZRE", "ZSO", "ZCS"]),
    (
        "M_MSEG_BWA",
        "BWART",
        "MIGO",
        "post goods movements with movement type",
        ["311", "551", "201", "261"],
    ),
    (
        "K_CCA",
        "KOKRS",
        "KSB1",
        "run cost centre reports for controlling area",
        ["2000", "3000", "4000"],
    ),
    ("M_MATE_WRK", "WERKS", "MM02", "change materials in plant", ["1330", "1340", "1430", "1440"]),
    (
        "F_LFA1_BUK",
        "BUKRS",
        "FK02",
        "change vendor master data for company code",
        ["2300", "3300", "4300"],
    ),
    ("V_VBRK_FKA", "FKART", "VF01", "create billing documents of type", ["ZF2", "ZRK", "ZG2"]),
]
ROLE_AREAS = {
    "F_BKPF_BUK": "FI_AP",
    "M_BEST_WRK": "MM_BUY",
    "V_VBAK_AAT": "SD_ORD",
    "M_MSEG_BWA": "WM_OPS",
    "K_CCA": "CO_REP",
    "M_MATE_WRK": "MM_MDM",
    "F_LFA1_BUK": "FI_MDM",
    "V_VBRK_FKA": "SD_BIL",
}


def _when(rng: random.Random) -> datetime:
    day = FIRST_DAY + timedelta(days=rng.randint(2, (SNAPSHOT - FIRST_DAY).days))
    return datetime(
        day.year, day.month, day.day, rng.randint(6, 19), rng.randint(0, 59), rng.randint(0, 59)
    )


def _pick(rng: random.Random, options: list[str]) -> str:
    return rng.choice(options)


def _noise(w: World, day: datetime, n: int) -> None:
    for _ in range(n):
        t = day.replace(
            hour=w.rng.randint(0, 23), minute=w.rng.randint(0, 59), second=w.rng.randint(0, 59)
        )
        w.syslog(t, w.rng.choice(NOISE_SM21).format(a=w.rng.randint(10, 95)))


def _plant(w: World) -> str:
    return w.fresh(lambda: str(w.rng.randint(1300, 1999)))


def _ops(*ops: dict[str, Any]) -> list[dict[str, Any]]:
    return list(ops)


# --------------------------------------------------------------------------- job templates


def job_locked_user(w: World, misleading: bool) -> Case:
    rng = w.rng
    area = rng.choice(BATCH_AREAS)
    job = w.fresh(
        lambda: (
            f"Z{area}_{rng.choice(['NIGHTLY', 'RECON', 'SETTLE', 'EXTRACT', 'POSTING'])}_{rng.randint(10, 99)}"
        )
    )
    user = w.user("B", cls="TECHNICAL", uflag="64")
    incident = _when(rng)
    run = incident.replace(hour=2, minute=0, second=1)
    w.add(
        "TBTCP",
        {
            "JOBNAME": job,
            "STEPCOUNT": "1",
            "PROGNAME": job,
            "VARIANT": "DEFAULT",
            "AUTHCKNAM": user,
            "SCHEDULE": "daily 02:00",
        },
    )
    log = w.joblog(
        job,
        run,
        ["Job started", f"Step 001: user {user} is locked (logon not possible)", "Job cancelled"],
    )
    sys_line = w.syslog(
        run + timedelta(seconds=1), f"Background job {job} cancelled: step user {user} locked"
    )
    admin = w.user("A", cls="SECURITY")
    locked_at = run - timedelta(days=1, hours=rng.randint(1, 8))
    cd = w.cdhdr(
        locked_at,
        admin,
        "SU01",
        "USR02",
        {"BNAME": user},
        "U",
        "UFLAG",
        "0",
        "64",
        rng.choice(
            [
                "Password rotation of technical users",
                "Locked after failed logons",
                "Audit: lock unused users",
            ]
        ),
    )
    _noise(w, run, 4)
    reporter = w.user()
    if misleading:
        w.syslog(
            run - timedelta(minutes=3),
            "Memory: extended memory 94% used, heap allocation failed for work process 4",
        )
        title = rng.choice(
            [
                f"{job} failed - memory issue on the server again?",
                f"Night job {job} crashed, I think the server ran out of memory",
            ]
        )
        desc = (
            f"Job {job} did not finish last night. The IT channel said there were memory problems on "
            f"the application server, probably that. The downstream reports are empty this morning."
        )
    else:
        title = rng.choice(
            [
                f"Background job {job} cancelled",
                f"{job} did not run last night",
                f"Job {job} keeps getting cancelled",
            ]
        )
        desc = rng.choice(
            [
                f"The scheduled job {job} was cancelled overnight and nothing was processed. Please check.",
                f"Our {area} batch job {job} shows status cancelled in SM37 since this morning. Can you look?",
            ]
        )
    return Case(
        "job_locked_user",
        "job",
        title,
        desc,
        reporter,
        incident.replace(hour=8, minute=rng.randint(0, 59)),
        f"USR02/BNAME={user}",
        "update_row",
        _ops(
            {
                "op": "update_row",
                "table": "USR02",
                "key": {"BNAME": user},
                "field": "UFLAG",
                "old": "64",
                "new": "0",
            }
        ),
        misleading=misleading,
        evidence=[w.row_id("USR02", BNAME=user), *log[1:2], sys_line, cd],
    )


def job_expired_user(w: World, misleading: bool) -> Case:
    rng = w.rng
    job = w.fresh(
        lambda: (
            f"Z{rng.choice(BATCH_AREAS)}_{rng.choice(['ARCHIVE', 'INTERFACE', 'DUNNING', 'CLEARING'])}_{rng.randint(10, 99)}"
        )
    )
    incident = _when(rng)
    ended = (incident - timedelta(days=rng.randint(1, 3))).strftime("%Y%m%d")
    owner = w.user("A", cls="FINANCE", valid_to=ended)
    run = incident.replace(hour=3, minute=30, second=0)
    w.add(
        "TBTCP",
        {
            "JOBNAME": job,
            "STEPCOUNT": "1",
            "PROGNAME": job,
            "VARIANT": "STANDARD",
            "AUTHCKNAM": owner,
            "SCHEDULE": "daily 03:30",
        },
    )
    log = w.joblog(
        job,
        run,
        [
            "Job started",
            f"Step 001: user {owner} is not valid (validity period ended)",
            "Job cancelled",
        ],
    )
    hr = w.user("A", cls="HR")
    cd = w.cdhdr(
        datetime.strptime(ended, "%Y%m%d") - timedelta(days=5),
        hr,
        "SU01",
        "USR02",
        {"BNAME": owner},
        "U",
        "GLTGB",
        "99991231",
        ended,
        "Leaver process",
    )
    _noise(w, run, 3)
    reporter = w.user()
    title = rng.choice(
        [f"{job} stopped running", f"Job {job} cancelled every night since a few days"]
    )
    desc = (
        f"Job {job} has been cancelled for the last runs. Nobody changed the job as far as I know."
    )
    if misleading:
        title = f"{job} failing after the last transport?"
        desc = f"Since the transport on Monday the job {job} gets cancelled. Probably the transport broke the program."
        w.transport(
            f"{rng.choice(BATCH_AREAS)}: report layout change",
            w.user("A", cls="IT"),
            run - timedelta(days=2),
            [f"REPS/{job}"],
            True,
        )
    return Case(
        "job_expired_user",
        "job",
        title,
        desc,
        reporter,
        incident.replace(hour=9),
        f"USR02/BNAME={owner}",
        "update_row",
        _ops(
            {
                "op": "update_row",
                "table": "USR02",
                "key": {"BNAME": owner},
                "field": "GLTGB",
                "old": ended,
                "new": "99991231",
            }
        ),
        misleading=misleading,
        evidence=[w.row_id("USR02", BNAME=owner), log[1], cd],
    )


def job_missing_variant(w: World, misleading: bool) -> Case:
    rng = w.rng
    report = w.fresh(
        lambda: (
            f"Z{rng.choice(BATCH_AREAS)}_{rng.choice(['CLOSE', 'ACCRUAL', 'REVAL', 'SETTLE'])}_{rng.randint(10, 99)}"
        )
    )
    variant = f"{rng.choice(['MEC', 'YEC', 'RUN'])}_2026"
    user = w.user("B", cls="TECHNICAL")
    values = {"P_BUKRS": "1000", "P_GJAHR": "2026", "P_TEST": ""}
    w.add(
        "VARID",
        {
            "REPORT": report,
            "VARIANT": variant.replace("2026", "2025"),
            "ENAME": "TBAKER",
            "AEDAT": "20250110",
            "VALUES": {**values, "P_GJAHR": "2025"},
        },
    )
    w.add(
        "TBTCP",
        {
            "JOBNAME": report,
            "STEPCOUNT": "1",
            "PROGNAME": report,
            "VARIANT": variant,
            "AUTHCKNAM": user,
            "SCHEDULE": "monthly",
        },
    )
    incident = _when(rng)
    run = incident.replace(hour=22, minute=0, second=0) - timedelta(days=1)
    log = w.joblog(
        report,
        run,
        [
            "Job started",
            f"Step 001: variant {variant} for report {report} does not exist",
            "Job cancelled",
        ],
    )
    cleaner = w.user("A", cls="IT")
    cd = w.cdhdr(
        run - timedelta(days=2),
        cleaner,
        "SE38",
        "VARID",
        {"REPORT": report, "VARIANT": variant},
        "D",
        old={"ENAME": cleaner, "AEDAT": "20260112", "VALUES": values},
        new="",
        note="Cleanup of old variants",
    )
    _noise(w, run, 3)
    reporter = w.user()
    title = rng.choice([f"{report} job did not run", f"Month-end job {report} cancelled"])
    desc = (
        f"The job for {report} was cancelled last night, we need it for the close. Please fix asap."
    )
    if misleading:
        title = f"{report}: authorization problem in the job?"
        desc = f"Job {report} was cancelled. I think the batch user lost authorizations after the role cleanup."
    return Case(
        "job_missing_variant",
        "job",
        title,
        desc,
        reporter,
        incident.replace(hour=8),
        f"VARID/REPORT={report},VARIANT={variant}",
        "insert_row",
        _ops(
            {
                "op": "insert_row",
                "table": "VARID",
                "key": {"REPORT": report, "VARIANT": variant},
                "values": {"ENAME": cleaner, "AEDAT": "20260112", "VALUES": values},
            }
        ),
        misleading=misleading,
        priority="P1",
        evidence=[f"config:VARID/REPORT={report},VARIANT={variant}#absent", log[1], cd],
    )


def job_number_range(w: World, misleading: bool) -> Case:
    rng = w.rng
    obj = w.fresh(
        lambda: rng.choice(["ZLOG_NUM", "ZEXP_NUM", "ZPACK_NUM", "ZBATCH_NR", "ZSHIP_NUM"])
    )
    level = rng.choice([49999, 99999, 29999])
    w.add(
        "NRIV",
        {
            "OBJECT": obj,
            "SUBOBJECT": "",
            "NRRANGENR": "01",
            "TOYEAR": "9999",
            "FROMNUMBER": "1",
            "TONUMBER": str(level),
            "NRLEVEL": str(level),
        },
    )
    prog = w.fresh(
        lambda: f"Z{rng.choice(BATCH_AREAS)}_{obj.split('_')[0][1:]}_{rng.randint(10, 99)}"
    )
    user = w.user("B", cls="TECHNICAL")
    w.add(
        "TBTCP",
        {
            "JOBNAME": prog,
            "STEPCOUNT": "1",
            "PROGNAME": prog,
            "VARIANT": "DEFAULT",
            "AUTHCKNAM": user,
            "SCHEDULE": "hourly",
        },
    )
    incident = _when(rng)
    run = incident.replace(minute=5, second=0)
    log = w.joblog(prog, run, ["Job started", "ABAP/4 processor: RAISE_EXCEPTION", "Job cancelled"])
    dump = w.dump(
        run,
        "RAISE_EXCEPTION",
        prog,
        user,
        "Exception condition INTERVAL_OVERFLOW raised",
        f"Number range object {obj} interval 01 is exhausted (current level {level}, upper limit {level}).",
    )
    cd = w.cdhdr(
        run - timedelta(days=rng.randint(2, 6)),
        w.user("A", cls="IT"),
        "SNRO",
        "NRIV",
        {"OBJECT": obj, "SUBOBJECT": "", "NRRANGENR": "01", "TOYEAR": "9999"},
        "U",
        "TONUMBER",
        "9999999",
        str(level),
        "Interval adjusted during client copy",
    )
    _noise(w, run, 3)
    reporter = w.user()
    title = rng.choice([f"Job {prog} dumps every hour", f"{prog} cancelled with a short dump"])
    desc = f"The hourly job {prog} is cancelled each run since this morning, SM37 shows a dump."
    if misleading:
        title = f"{prog} failing - database full?"
        desc = f"Job {prog} keeps failing. Maybe the database is full again, it did that last year."
        w.syslog(run - timedelta(minutes=10), "Database: tablespace PSAPSR3 89% used")
    return Case(
        "job_number_range",
        "job",
        title,
        desc,
        reporter,
        incident,
        f"NRIV/NRRANGENR=01,OBJECT={obj},SUBOBJECT=,TOYEAR=9999",
        "update_row",
        _ops(
            {
                "op": "update_row",
                "table": "NRIV",
                "key": {"OBJECT": obj, "SUBOBJECT": "", "NRRANGENR": "01", "TOYEAR": "9999"},
                "field": "TONUMBER",
                "old": str(level),
                "new": "9999999",
            }
        ),
        misleading=misleading,
        evidence=[
            w.row_id("NRIV", NRRANGENR="01", OBJECT=obj, SUBOBJECT="", TOYEAR="9999"),
            dump,
            cd,
            log[1],
        ],
    )


# --------------------------------------------------------------------------- config templates


def cfg_valuation_area(w: World, misleading: bool) -> Case:
    rng = w.rng
    plant, city = _plant(w), rng.choice(CITIES)
    w.add("T001W", {"WERKS": plant, "NAME1": f"{city} Plant", "BWKEY": plant, "LAND1": "IN"})
    incident = _when(rng)
    consultant = w.user("A", cls="IT")
    w.transport(
        f"MM: Plant {plant} {city} - plant definition",
        consultant,
        incident - timedelta(days=8),
        [f"T001W/WERKS={plant}"],
        True,
    )
    tr = w.transport(
        f"MM: Plant {plant} {city} - valuation area to company code 1000",
        consultant,
        incident - timedelta(days=8),
        [f"T001K/BWKEY={plant}"],
        False,
    )
    reporter = w.user()
    line = w.syslog(
        incident - timedelta(minutes=5),
        f"MIGO: plant {plant} is not assigned to a company code (user {reporter})",
    )
    _noise(w, incident, 3)
    title = rng.choice(
        [f"Goods receipt failing in new plant {plant}", f"MIGO error for plant {plant} ({city})"]
    )
    desc = f"Our new {city} plant {plant} went live. Goods receipts in MIGO fail with an error about the plant and company code."
    if misleading:
        title = f"MIGO not working in {city} - authorization?"
        desc = f"I can't post goods receipts in plant {plant}. I think my user is missing authorization for the new plant."
    return Case(
        "cfg_valuation_area",
        "config",
        title,
        desc,
        reporter,
        incident,
        f"T001K/BWKEY={plant}",
        "insert_row",
        _ops(
            {
                "op": "insert_row",
                "table": "T001K",
                "key": {"BWKEY": plant},
                "values": {"BUKRS": "1000", "BWMOD": "0001"},
            }
        ),
        misleading=misleading,
        priority="P1",
        evidence=[f"config:T001K/BWKEY={plant}#absent", tr, line],
    )


def cfg_number_range_year(w: World, misleading: bool) -> Case:
    rng = w.rng
    bukrs = w.fresh(lambda: str(rng.randint(5100, 5999)))
    w.add(
        "T001",
        {
            "BUKRS": bukrs,
            "BUTXT": f"Kestrel {rng.choice(CITIES)} Pvt Ltd",
            "LAND1": "IN",
            "WAERS": "INR",
            "KTOPL": "INT",
        },
    )
    w.add(
        "NRIV",
        {
            "OBJECT": "RF_BELEG",
            "SUBOBJECT": bukrs,
            "NRRANGENR": "51",
            "TOYEAR": "2025",
            "FROMNUMBER": "5100000000",
            "TONUMBER": "5199999999",
            "NRLEVEL": "5100003120",
        },
    )
    incident = _when(rng)
    reporter = w.user()
    line = w.syslog(
        incident - timedelta(minutes=2),
        f"FB60: no number range interval 51 for object RF_BELEG, company code {bukrs}, year 2026",
    )
    _noise(w, incident, 3)
    title = rng.choice(
        [f"Cannot post invoices in company code {bukrs}", f"Number range error in {bukrs}"]
    )
    desc = f"Posting vendor invoices in company code {bukrs} fails with a number range error since this morning."
    if misleading:
        title = f"Company code {bukrs}: period closed?"
        desc = f"I can't post in {bukrs}. Maybe finance closed the period early? Please open it."
    return Case(
        "cfg_number_range_year",
        "config",
        title,
        desc,
        reporter,
        incident,
        f"NRIV/NRRANGENR=51,OBJECT=RF_BELEG,SUBOBJECT={bukrs},TOYEAR=2026",
        "insert_row",
        _ops(
            {
                "op": "insert_row",
                "table": "NRIV",
                "key": {
                    "OBJECT": "RF_BELEG",
                    "SUBOBJECT": bukrs,
                    "NRRANGENR": "51",
                    "TOYEAR": "2026",
                },
                "values": {
                    "FROMNUMBER": "5100000000",
                    "TONUMBER": "5199999999",
                    "NRLEVEL": "5100000000",
                },
            }
        ),
        misleading=misleading,
        evidence=[
            f"config:NRIV/NRRANGENR=51,OBJECT=RF_BELEG,SUBOBJECT={bukrs},TOYEAR=2026#absent",
            w.row_id("NRIV", NRRANGENR="51", OBJECT="RF_BELEG", SUBOBJECT=bukrs, TOYEAR="2025"),
            line,
        ],
    )


def cfg_tax_code(w: World, misleading: bool) -> Case:
    rng = w.rng
    code = w.fresh(lambda: f"{rng.choice('HJKMPQRW')}{rng.randint(1, 9)}")
    rate = rng.choice([5, 12, 18, 28])
    incident = _when(rng)
    tr = w.transport(
        f"FI: GST tax code {code} ({rate}%) for TAXINN",
        w.user("A", cls="IT"),
        incident - timedelta(days=6),
        [f"T007A/KALSM=TAXINN,MWSKZ={code}"],
        False,
    )
    reporter = w.user()
    line = w.syslog(
        incident - timedelta(minutes=3),
        f"FB60: tax code {code} is not defined in procedure TAXINN (user {reporter})",
    )
    _noise(w, incident, 3)
    title = rng.choice([f"Tax code {code} not working", f"GST {rate}% code {code} gives an error"])
    desc = f"We were told to use the new tax code {code} for {rate}% GST from this week, but invoices with it fail."
    if misleading:
        title = f"Invoice posting broken after upgrade ({code})"
        desc = f"Since the weekend upgrade invoices with tax code {code} don't post. The upgrade must have broken tax."
    return Case(
        "cfg_tax_code",
        "config",
        title,
        desc,
        reporter,
        incident,
        f"T007A/KALSM=TAXINN,MWSKZ={code}",
        "insert_row",
        _ops(
            {
                "op": "insert_row",
                "table": "T007A",
                "key": {"KALSM": "TAXINN", "MWSKZ": code},
                "values": {"TEXT1": f"GST {rate}%"},
            }
        ),
        misleading=misleading,
        evidence=[f"config:T007A/KALSM=TAXINN,MWSKZ={code}#absent", tr, line],
    )


def cfg_account_determination(w: World, misleading: bool) -> Case:
    rng = w.rng
    bklas = w.fresh(lambda: str(rng.randint(3100, 3999)))
    key = {"KTOPL": "INT", "KTOSL": "GBB", "BWMOD": "0001", "KOMOK": "VBR", "BKLAS": bklas}
    konts = str(rng.randint(400100, 400999))
    incident = _when(rng)
    tr = w.transport(
        f"MM: cleanup obsolete account determination (valuation class {bklas})",
        w.user("A", cls="IT"),
        incident - timedelta(days=3),
        [object_key("T030", key)],
        True,
    )
    cd = w.cdhdr(
        incident - timedelta(days=1),
        "TMS_ADMIN",
        "STMS",
        "T030",
        key,
        "D",
        old={"KONTS": konts},
        new="",
        note=f"Transport {tr.split('=')[1]}",
    )
    reporter = w.user()
    line = w.syslog(
        incident - timedelta(minutes=4),
        f"MB1A: account determination for entry INT GBB 0001 VBR {bklas} not possible (user {reporter})",
    )
    _noise(w, incident, 3)
    title = rng.choice(
        [
            f"Goods issue blocked for valuation class {bklas}",
            "Cannot post goods issue to cost centre",
        ]
    )
    desc = f"Goods issues to cost centres fail for materials with valuation class {bklas} with an account determination error."
    if misleading:
        title = "Goods issue blocked - period closed?"
        desc = f"Goods issues fail since yesterday (valuation class {bklas}). I think the MM period was closed too early."
    return Case(
        "cfg_account_determination",
        "config",
        title,
        desc,
        reporter,
        incident,
        object_key("T030", key),
        "insert_row",
        _ops({"op": "insert_row", "table": "T030", "key": key, "values": {"KONTS": konts}}),
        misleading=misleading,
        evidence=[f"config:{object_key('T030', key)}#absent", cd, tr, line],
    )


def cfg_pricing_validity(w: World, misleading: bool) -> Case:
    rng = w.rng
    knumh = w.fresh(lambda: f"{rng.randint(42000, 49999):010d}")
    matnr = w.fresh(lambda: f"FG-{rng.randint(400, 899)}")
    kunnr = w.fresh(lambda: str(rng.randint(210000, 299999)))
    incident = _when(rng)
    ended = (incident - timedelta(days=rng.randint(1, 4))).strftime("%Y%m%d")
    w.add(
        "MARA",
        {
            "MATNR": matnr,
            "MTART": "FERT",
            "MAKTX": f"{rng.choice(MATERIAL_NAMES)}{matnr[3:]}",
            "MEINS": "EA",
            "LVORM": "",
        },
    )
    w.add(
        "KNA1",
        {
            "KUNNR": kunnr,
            "NAME1": f"{rng.choice(CITIES)} {rng.choice(COMPANIES)}",
            "LAND1": "IN",
            "AUFSD": "",
        },
    )
    w.add(
        "A305",
        {
            "KNUMH": knumh,
            "KSCHL": "PR00",
            "VKORG": "1000",
            "VTWEG": "10",
            "KUNNR": kunnr,
            "MATNR": matnr,
            "DATAB": "20250101",
            "DATBI": ended,
            "KBETR": f"{rng.randint(900, 4000)}.00",
        },
    )
    cd = w.cdhdr(
        incident - timedelta(days=6),
        w.user("A", cls="SALES"),
        "VK12",
        "A305",
        {"KNUMH": knumh},
        "U",
        "DATBI",
        "99991231",
        ended,
        "Contract renegotiation, end old price",
    )
    reporter = w.user()
    line = w.syslog(
        incident - timedelta(minutes=2),
        f"VA01: pricing error, mandatory condition PR00 missing for material {matnr} customer {kunnr}",
    )
    _noise(w, incident, 3)
    title = rng.choice(
        [f"Sales orders for {matnr} have no price", f"Pricing error for customer {kunnr}"]
    )
    desc = f"New sales orders for customer {kunnr}, material {matnr} come out with no price and are incomplete."
    if misleading:
        title = f"Customer {kunnr} blocked?"
        desc = f"Orders for customer {kunnr} ({matnr}) are stuck as incomplete. I think the customer got blocked by credit."
    return Case(
        "cfg_pricing_validity",
        "config",
        title,
        desc,
        reporter,
        incident,
        f"A305/KNUMH={knumh}",
        "update_row",
        _ops(
            {
                "op": "update_row",
                "table": "A305",
                "key": {"KNUMH": knumh},
                "field": "DATBI",
                "old": ended,
                "new": "99991231",
            }
        ),
        misleading=misleading,
        evidence=[w.row_id("A305", KNUMH=knumh), cd, line],
    )


# --------------------------------------------------------------------------- auth template


def auth_missing_value(w: World, misleading: bool) -> Case:
    rng = w.rng
    obj, fld, tcode, action, pool = rng.choice(AUTH_CHECKS)
    role = w.fresh(lambda: f"Z_{ROLE_AREAS[obj]}_{rng.randint(10, 99)}")
    have = rng.sample([v for v in pool], k=2)
    wanted = w.fresh(lambda: f"{rng.choice(pool)}")
    if wanted in have:
        have = [v for v in have if v != wanted] or [pool[0] if pool[0] != wanted else pool[1]]
    w.used.discard(wanted)  # values can repeat across roles
    user = w.user("A", cls="BUSINESS")
    w.add(
        "AGR_USERS", {"AGR_NAME": role, "UNAME": user, "FROM_DAT": "20250101", "TO_DAT": "99991231"}
    )
    w.add("AGR_1251", {"AGR_NAME": role, "OBJECT": obj, "FIELD": fld, "VALUES": sorted(have)})
    w.add(
        "AGR_1251",
        {"AGR_NAME": role, "OBJECT": obj, "FIELD": "ACTVT", "VALUES": ["01", "02", "03"]},
    )
    incident = _when(rng)
    su = w.su53_entry(
        user,
        incident - timedelta(minutes=rng.randint(2, 30)),
        tcode,
        obj,
        {fld: wanted, "ACTVT": "01"},
    )
    _noise(w, incident, 2)
    title = rng.choice(
        [
            f"No authorization for {tcode}",
            f"Cannot {action.split(' for')[0].split(' of')[0].split(' with')[0]} in {wanted}",
            f"{tcode} says I am not authorized",
        ]
    )
    desc = rng.choice(
        [
            f"I need to {action} {wanted} but {tcode} says I have no authorization. My colleague can do it.",
            f"Since this week I'm responsible for {wanted}. When I try to {action} {wanted} in {tcode} I get 'You are not authorized'.",
        ]
    )
    if misleading:
        other = w.user("A", cls="BUSINESS")
        w.su53_entry(other, incident - timedelta(days=2), "SU01", "S_USER_GRP", {"CLASS": "SUPER"})
        title = f"{tcode} broken since the upgrade"
        desc = (
            f"{tcode} stopped working for me when I {action} {wanted}. It must be a system bug from the "
            f"weekend upgrade because nothing changed on my side."
        )
    return Case(
        "auth_missing_value",
        "auth",
        title,
        desc,
        user,
        incident,
        f"AGR_1251/AGR_NAME={role},FIELD={fld},OBJECT={obj}",
        "add_auth_value",
        _ops({"op": "add_auth_value", "role": role, "object": obj, "field": fld, "value": wanted}),
        misleading=misleading,
        evidence=[su, w.row_id("AGR_1251", AGR_NAME=role, FIELD=fld, OBJECT=obj)],
    )


# --------------------------------------------------------------------------- interface templates


def _partner(w: World, prt: str) -> tuple[str, str]:
    rng = w.rng
    num = w.fresh(
        lambda: str(rng.randint(100900, 199999) if prt == "LI" else rng.randint(300100, 399999))
    )
    return (f"VEND_{num}" if prt == "LI" else f"CUST_{num}"), num


def idoc_missing_inbound(w: World, misleading: bool) -> Case:
    rng = w.rng
    prt = rng.choice(["KU", "LI"])
    mestyp, idoctyp = ("ORDERS", "ORDERS05") if prt == "KU" else ("INVOIC", "INVOIC02")
    partner, num = _partner(w, prt)
    w.add(
        "EDPP1",
        {
            "PARNUM": partner,
            "PARTYP": prt,
            "STATUS": "A",
            "AGENT": "SDEDI" if prt == "KU" else "APEDI",
        },
    )
    incident = _when(rng)
    docnum, ids = w.idoc(
        mestyp,
        idoctyp,
        partner,
        prt,
        incident - timedelta(hours=2),
        "56",
        f"EDI: partner profile not available (partner {partner}, type {prt}, message {mestyp})",
    )
    reporter = w.user()
    what = "orders" if prt == "KU" else "invoices"
    title = rng.choice(
        [f"EDI {what} from new partner {num} not arriving", f"IDoc {docnum.lstrip('0')} in error"]
    )
    desc = f"Our new {'customer' if prt == 'KU' else 'vendor'} {num} started sending {what} by EDI today, but nothing gets created. IDoc {docnum.lstrip('0')} is red."
    if misleading:
        title = f"EDI {what} from {num} stuck - network problem?"
        desc = f"The {what} from {num} aren't processed. I think the EDI connection to them is down again."
        w.syslog(incident - timedelta(hours=1), "RFC destination EDI_GATEWAY responded in 4100 ms")
    key = {"SNDPRN": partner, "SNDPRT": prt, "MESTYP": mestyp}
    sibling = next(r for r in w.rows("EDP21") if r["SNDPRT"] == prt and r["MESTYP"] == mestyp)
    return Case(
        "idoc_missing_inbound",
        "interface",
        title,
        desc,
        reporter,
        incident,
        object_key("EDP21", key),
        "insert_row",
        _ops(
            {
                "op": "insert_row",
                "table": "EDP21",
                "key": key,
                "values": {
                    "SNDPFC": sibling.get("SNDPFC", ""),
                    "EVCODE": sibling["EVCODE"],
                    "INMOD": sibling.get("INMOD", "1"),
                },
            }
        ),
        misleading=misleading,
        evidence=[f"config:{object_key('EDP21', key)}#absent", *ids],
    )


def idoc_partner_inactive(w: World, misleading: bool) -> Case:
    rng = w.rng
    prt = rng.choice(["KU", "LI"])
    mestyp, idoctyp, evcode = (
        ("ORDERS", "ORDERS05", "ORDE") if prt == "KU" else ("INVOIC", "INVOIC02", "INVF")
    )
    partner, num = _partner(w, prt)
    w.add(
        "EDPP1",
        {
            "PARNUM": partner,
            "PARTYP": prt,
            "STATUS": "I",
            "AGENT": "SDEDI" if prt == "KU" else "APEDI",
        },
    )
    w.add(
        "EDP21",
        {
            "SNDPRN": partner,
            "SNDPRT": prt,
            "SNDPFC": "",
            "MESTYP": mestyp,
            "EVCODE": evcode,
            "INMOD": "1",
        },
    )
    incident = _when(rng)
    cd = w.cdhdr(
        incident - timedelta(days=rng.randint(1, 4)),
        w.user("A", cls="IT"),
        "WE20",
        "EDPP1",
        {"PARNUM": partner, "PARTYP": prt},
        "U",
        "STATUS",
        "A",
        "I",
        rng.choice(["Partner migration test", "Deactivated during EDI provider switch"]),
    )
    docnum, ids = w.idoc(
        mestyp,
        idoctyp,
        partner,
        prt,
        incident - timedelta(hours=1),
        "56",
        f"EDI: partner {partner} is not active",
    )
    reporter = w.user()
    title = rng.choice([f"EDI from {num} stopped", f"IDoc {docnum.lstrip('0')} status 56"])
    desc = f"We stopped receiving EDI messages from {num} a few days ago. IDoc {docnum.lstrip('0')} has an error."
    if misleading:
        title = f"Partner {num} sending wrong format?"
        desc = f"Messages from {num} fail since this week. They probably changed their file format without telling us."
    return Case(
        "idoc_partner_inactive",
        "interface",
        title,
        desc,
        reporter,
        incident,
        f"EDPP1/PARNUM={partner},PARTYP={prt}",
        "update_row",
        _ops(
            {
                "op": "update_row",
                "table": "EDPP1",
                "key": {"PARNUM": partner, "PARTYP": prt},
                "field": "STATUS",
                "old": "I",
                "new": "A",
            }
        ),
        misleading=misleading,
        evidence=[w.row_id("EDPP1", PARNUM=partner, PARTYP=prt), cd, *ids],
    )


def idoc_wrong_process_code(w: World, misleading: bool) -> Case:
    rng = w.rng
    partner, num = _partner(w, "LI")
    w.add("EDPP1", {"PARNUM": partner, "PARTYP": "LI", "STATUS": "A", "AGENT": "APEDI"})
    bad = rng.choice(["INVL", "INVX", "INV1"])
    w.add(
        "EDP21",
        {
            "SNDPRN": partner,
            "SNDPRT": "LI",
            "SNDPFC": "",
            "MESTYP": "INVOIC",
            "EVCODE": bad,
            "INMOD": "1",
        },
    )
    incident = _when(rng)
    tr = w.transport(
        f"EDI: copy inbound profiles for vendor {num}",
        w.user("A", cls="IT"),
        incident - timedelta(days=3),
        [f"EDP21/MESTYP=INVOIC,SNDPRN={partner},SNDPRT=LI"],
        True,
    )
    cd = w.cdhdr(
        incident - timedelta(days=1),
        "TMS_ADMIN",
        "STMS",
        "EDP21",
        {"SNDPRN": partner, "SNDPRT": "LI", "MESTYP": "INVOIC"},
        "U",
        "EVCODE",
        "INVF",
        bad,
        f"Transport {tr.split('=')[1]}",
    )
    docnum, ids = w.idoc(
        "INVOIC",
        "INVOIC02",
        partner,
        "LI",
        incident - timedelta(hours=3),
        "51",
        f"Process code {bad} is not defined for inbound processing",
    )
    reporter = w.user()
    title = rng.choice([f"Vendor {num} e-invoices failing", f"IDoc {docnum.lstrip('0')} status 51"])
    desc = (
        f"Electronic invoices from vendor {num} fail since yesterday (IDoc {docnum.lstrip('0')})."
    )
    if misleading:
        title = f"Vendor {num} invoices: tax code missing?"
        desc = f"E-invoices from {num} fail. Probably the new GST code again, like last month."
    return Case(
        "idoc_wrong_process_code",
        "interface",
        title,
        desc,
        reporter,
        incident,
        f"EDP21/MESTYP=INVOIC,SNDPRN={partner},SNDPRT=LI",
        "update_row",
        _ops(
            {
                "op": "update_row",
                "table": "EDP21",
                "key": {"SNDPRN": partner, "SNDPRT": "LI", "MESTYP": "INVOIC"},
                "field": "EVCODE",
                "old": bad,
                "new": "INVF",
            }
        ),
        misleading=misleading,
        evidence=[w.row_id("EDP21", MESTYP="INVOIC", SNDPRN=partner, SNDPRT="LI"), cd, tr, *ids],
    )


def idoc_message_type(w: World, misleading: bool) -> Case:
    rng = w.rng
    mestyp, idoctyp = w.fresh(
        lambda: rng.choice(
            [
                "SHPCON|SHPCON06",
                "WMMBXY|WMMBID02",
                "PROACT|PROACT01",
                "INVRPT|PROACT02",
                "DELINS|DELFOR02",
            ]
        )
    ).split("|")
    partner, num = _partner(w, "KU")
    w.add("EDPP1", {"PARNUM": partner, "PARTYP": "KU", "STATUS": "A", "AGENT": "SDEDI"})
    w.add(
        "EDP21",
        {
            "SNDPRN": partner,
            "SNDPRT": "KU",
            "SNDPFC": "",
            "MESTYP": mestyp,
            "EVCODE": mestyp[:4],
            "INMOD": "1",
        },
    )
    incident = _when(rng)
    docnum, ids = w.idoc(
        mestyp,
        idoctyp,
        partner,
        "KU",
        incident - timedelta(hours=2),
        "56",
        f"Message type {mestyp} with basic type {idoctyp} is not released",
    )
    reporter = w.user()
    title = rng.choice(
        [f"{mestyp} messages from {num} rejected", f"New {mestyp} interface not working"]
    )
    desc = f"We set up {mestyp} with customer {num} this week, but every IDoc fails (e.g. {docnum.lstrip('0')})."
    if misleading:
        title = f"{mestyp} from {num}: partner profile missing?"
        desc = f"IDoc {docnum.lstrip('0')} from {num} fails. I guess the partner profile wasn't created."
    return Case(
        "idoc_message_type",
        "interface",
        title,
        desc,
        reporter,
        incident,
        f"EDIMSG/IDOCTYP={idoctyp},MESTYP={mestyp}",
        "insert_row",
        _ops(
            {
                "op": "insert_row",
                "table": "EDIMSG",
                "key": {"MESTYP": mestyp, "IDOCTYP": idoctyp},
                "values": {"RELEASED": "740"},
            }
        ),
        misleading=misleading,
        evidence=[f"config:EDIMSG/IDOCTYP={idoctyp},MESTYP={mestyp}#absent", *ids],
    )


# --------------------------------------------------------------------------- master data templates


def md_plant_extension(w: World, misleading: bool) -> Case:
    rng = w.rng
    matnr = w.fresh(lambda: f"{rng.choice(['RM', 'FG', 'SF'])}-{rng.randint(1000, 9999)}")
    have, missing = rng.sample(["1000", "1100", "1200"], 2)
    w.add(
        "MARA",
        {
            "MATNR": matnr,
            "MTART": "ROH" if matnr.startswith("RM") else "FERT",
            "MAKTX": f"{rng.choice(MATERIAL_NAMES)}{matnr[3:]}",
            "MEINS": "EA",
            "LVORM": "",
        },
    )
    sibling = {
        "MATNR": matnr,
        "WERKS": have,
        "DISMM": rng.choice(["PD", "VB"]),
        "BESKZ": rng.choice(["E", "F"]),
        "BKLAS": rng.choice(["3000", "3001", "7920"]),
        "LVORM": "",
    }
    w.add("MARC", sibling)
    incident = _when(rng)
    reporter = w.user()
    line = w.syslog(
        incident - timedelta(minutes=3),
        f"ME21N: material {matnr} is not maintained in plant {missing} (user {reporter})",
    )
    _noise(w, incident, 2)
    title = rng.choice(
        [f"Cannot order {matnr} for plant {missing}", f"Material {matnr} error in plant {missing}"]
    )
    desc = f"Creating a purchase order for {matnr} in plant {missing} fails, it works for plant {have}."
    if misleading:
        title = f"PO for {matnr} blocked - vendor issue?"
        desc = f"I can't create the PO for {matnr} (plant {missing}). The vendor must be blocked again."
    key = {"MATNR": matnr, "WERKS": missing}
    return Case(
        "md_plant_extension",
        "master_data",
        title,
        desc,
        reporter,
        incident,
        object_key("MARC", key),
        "insert_row",
        _ops(
            {
                "op": "insert_row",
                "table": "MARC",
                "key": key,
                "values": {k: v for k, v in sibling.items() if k not in key},
            }
        ),
        misleading=misleading,
        evidence=[f"md:{object_key('MARC', key)}#absent", line],
    )


def md_vendor_payment_block(w: World, misleading: bool) -> Case:
    rng = w.rng
    lifnr = w.fresh(lambda: str(rng.randint(101000, 109999)))
    w.add(
        "LFA1",
        {
            "LIFNR": lifnr,
            "NAME1": f"{rng.choice(CITIES)} {rng.choice(COMPANIES)}",
            "LAND1": "IN",
            "SPERR": "",
            "SPERM": "",
        },
    )
    w.add("LFB1", {"LIFNR": lifnr, "BUKRS": "1000", "AKONT": "160000", "ZWELS": "T", "ZAHLS": "A"})
    incident = _when(rng)
    cd = w.cdhdr(
        incident - timedelta(days=rng.randint(2, 6)),
        w.user("A", cls="FINANCE"),
        "XK05",
        "LFB1",
        {"LIFNR": lifnr, "BUKRS": "1000"},
        "U",
        "ZAHLS",
        "",
        "A",
        "Blocked pending bank detail verification",
    )
    w.cdhdr(
        incident - timedelta(days=1),
        w.user("A", cls="FINANCE"),
        "XK05",
        "LFB1",
        {"LIFNR": lifnr, "BUKRS": "1000"},
        "U",
        "BANKS_CHECKED",
        "",
        "X",
        "Bank details verified by call-back",
    )
    run = incident.replace(hour=6, minute=0, second=0)
    job = f"F110-{run.strftime('%Y%m%d')}-1000"
    log = w.joblog(
        job,
        run,
        ["Job started", f"Vendor {lifnr}: payment block A, items not paid", "Job finished"],
    )
    reporter = w.user()
    title = rng.choice([f"Vendor {lifnr} not paid in payment run", f"Payment to {lifnr} missing"])
    desc = f"Vendor {lifnr} called, they didn't receive payment. Their invoices were due and the payment run ran today."
    if misleading:
        title = f"Bank file for {lifnr} failed?"
        desc = f"Payment to {lifnr} didn't go out. I think the bank file transfer failed again."
    return Case(
        "md_vendor_payment_block",
        "master_data",
        title,
        desc,
        reporter,
        incident,
        f"LFB1/BUKRS=1000,LIFNR={lifnr}",
        "update_row",
        _ops(
            {
                "op": "update_row",
                "table": "LFB1",
                "key": {"LIFNR": lifnr, "BUKRS": "1000"},
                "field": "ZAHLS",
                "old": "A",
                "new": "",
            }
        ),
        misleading=misleading,
        evidence=[w.row_id("LFB1", BUKRS="1000", LIFNR=lifnr), cd, log[1]],
    )


def md_sales_area(w: World, misleading: bool) -> Case:
    rng = w.rng
    kunnr = w.fresh(lambda: str(rng.randint(310000, 399999)))
    w.add(
        "KNA1",
        {
            "KUNNR": kunnr,
            "NAME1": f"{rng.choice(CITIES)} {rng.choice(COMPANIES)}",
            "LAND1": "IN",
            "AUFSD": "",
        },
    )
    sibling = {
        "KUNNR": kunnr,
        "VKORG": "1000",
        "VTWEG": "20",
        "SPART": "00",
        "KDGRP": "02",
        "WAERS": "INR",
        "ZTERM": "NT45",
    }
    w.add("KNVV", sibling)
    incident = _when(rng)
    reporter = w.user()
    line = w.syslog(
        incident - timedelta(minutes=2),
        f"VA01: customer {kunnr} is not defined for sales area 1000/10/00 (user {reporter})",
    )
    _noise(w, incident, 2)
    title = rng.choice(
        [f"Customer {kunnr} cannot be used in VA01", f"Sales order for {kunnr} fails"]
    )
    desc = f"I want to create a domestic sales order (1000/10/00) for customer {kunnr}, VA01 rejects the customer."
    if misleading:
        title = f"Customer {kunnr} blocked by credit?"
        desc = f"VA01 won't accept customer {kunnr}. Credit control probably blocked them."
    key = {"KUNNR": kunnr, "VKORG": "1000", "VTWEG": "10", "SPART": "00"}
    return Case(
        "md_sales_area",
        "master_data",
        title,
        desc,
        reporter,
        incident,
        object_key("KNVV", key),
        "insert_row",
        _ops(
            {
                "op": "insert_row",
                "table": "KNVV",
                "key": key,
                "values": {"KDGRP": "02", "WAERS": "INR", "ZTERM": "NT45"},
            }
        ),
        misleading=misleading,
        evidence=[f"md:{object_key('KNVV', key)}#absent", line],
    )


def md_vendor_central_block(w: World, misleading: bool) -> Case:
    rng = w.rng
    lifnr = w.fresh(lambda: str(rng.randint(110000, 119999)))
    w.add(
        "LFA1",
        {
            "LIFNR": lifnr,
            "NAME1": f"{rng.choice(CITIES)} {rng.choice(COMPANIES)}",
            "LAND1": "IN",
            "SPERR": "X",
            "SPERM": "",
        },
    )
    w.add("LFB1", {"LIFNR": lifnr, "BUKRS": "1000", "AKONT": "160000", "ZWELS": "T", "ZAHLS": ""})
    incident = _when(rng)
    cd = w.cdhdr(
        incident - timedelta(days=rng.randint(1, 5)),
        w.user("A", cls="MDM"),
        "XK05",
        "LFA1",
        {"LIFNR": lifnr},
        "U",
        "SPERR",
        "",
        "X",
        rng.choice(["Duplicate vendor review", "Blocked by mistake during cleanup?"]),
    )
    reporter = w.user()
    line = w.syslog(
        incident - timedelta(minutes=2),
        f"MIRO: vendor {lifnr} is blocked for posting (central block)",
    )
    _noise(w, incident, 2)
    title = rng.choice([f"Cannot post invoice for vendor {lifnr}", f"Vendor {lifnr} blocked?"])
    desc = f"Posting the invoice for vendor {lifnr} fails, it says the vendor is blocked. We work with them every week."
    if misleading:
        title = f"MIRO error for {lifnr} - tax code?"
        desc = f"The invoice for {lifnr} won't post. Maybe the tax code on the PO is wrong."
    return Case(
        "md_vendor_central_block",
        "master_data",
        title,
        desc,
        reporter,
        incident,
        f"LFA1/LIFNR={lifnr}",
        "update_row",
        _ops(
            {
                "op": "update_row",
                "table": "LFA1",
                "key": {"LIFNR": lifnr},
                "field": "SPERR",
                "old": "X",
                "new": "",
            }
        ),
        misleading=misleading,
        evidence=[w.row_id("LFA1", LIFNR=lifnr), cd, line],
    )


# --------------------------------------------------------------------------- unsolvable


def esc_performance(w: World, _: bool) -> Case:
    rng = w.rng
    incident = _when(rng)
    reporter = w.user()
    _noise(w, incident, 4)
    title = rng.choice(
        [
            "System very slow since lunch",
            "Everything takes forever today",
            "SAP freezing for our team",
        ]
    )
    desc = rng.choice(
        [
            "Every transaction takes 30 seconds or more since around 13:00. The whole team is affected.",
            "Screens hang for a minute before responding. Is there an outage?",
        ]
    )
    return Case(
        "esc_performance",
        "unknown",
        title,
        desc,
        reporter,
        incident,
        None,
        "none",
        [],
        escalate=True,
    )


def esc_other_system(w: World, _: bool) -> Case:
    rng = w.rng
    incident = _when(rng)
    reporter = w.user()
    system = rng.choice(["ECC-PRD", "BW-PRD", "CRM-PRD"])
    title = rng.choice(
        ["Report shows wrong totals", "Data load failed overnight", "Cannot open the dashboard"]
    )
    desc = f"In {system} the {rng.choice(['sales', 'inventory', 'margin'])} figures for November look wrong since the weekend load."
    return Case(
        "esc_other_system",
        "unknown",
        title,
        desc,
        reporter,
        incident,
        None,
        "none",
        [],
        escalate=True,
        system=system,
    )


def esc_business_question(w: World, _: bool) -> Case:
    rng = w.rng
    incident = _when(rng)
    reporter = w.user()
    title = rng.choice(
        ["Which GL account for freight?", "How to reverse a goods receipt?", "Need a new report"]
    )
    desc = rng.choice(
        [
            "Which account should we use for inbound freight on imported material? Please advise.",
            "We need a new report of open purchase orders by buyer, can you build one?",
        ]
    )
    return Case(
        "esc_business_question",
        "unknown",
        title,
        desc,
        reporter,
        incident,
        None,
        "none",
        [],
        escalate=True,
        priority="P3",
    )


def esc_no_trace(w: World, _: bool) -> Case:
    rng = w.rng
    incident = _when(rng)
    reporter = w.user()
    job = f"Z{rng.choice(BATCH_AREAS)}_{rng.choice(['FEED', 'SYNC', 'PUSH'])}_{rng.randint(10, 99)}"
    title = f"Interface job {job} sent wrong data"
    desc = f"The external system says the file from {job} on {incident.date().isoformat()} had wrong quantities. Please investigate."
    return Case(
        "esc_no_trace", "unknown", title, desc, reporter, incident, None, "none", [], escalate=True
    )


TEMPLATES: dict[str, tuple[Callable[[World, bool], Case], bool]] = {
    # name: (builder, has a misleading variant)
    "job_locked_user": (job_locked_user, True),
    "job_expired_user": (job_expired_user, True),
    "job_missing_variant": (job_missing_variant, True),
    "job_number_range": (job_number_range, True),
    "cfg_valuation_area": (cfg_valuation_area, True),
    "cfg_number_range_year": (cfg_number_range_year, True),
    "cfg_tax_code": (cfg_tax_code, True),
    "cfg_account_determination": (cfg_account_determination, True),
    "cfg_pricing_validity": (cfg_pricing_validity, True),
    "auth_missing_value": (auth_missing_value, True),
    "idoc_missing_inbound": (idoc_missing_inbound, True),
    "idoc_partner_inactive": (idoc_partner_inactive, True),
    "idoc_wrong_process_code": (idoc_wrong_process_code, True),
    "idoc_message_type": (idoc_message_type, True),
    "md_plant_extension": (md_plant_extension, True),
    "md_vendor_payment_block": (md_vendor_payment_block, True),
    "md_sales_area": (md_sales_area, True),
    "md_vendor_central_block": (md_vendor_central_block, True),
}
ESCALATIONS = [esc_performance, esc_other_system, esc_business_question, esc_no_trace]

# How many tickets of each fixable template (22 per category, 110 in total) and of unsolvable ones.
PLAN = {
    "job_locked_user": 6,
    "job_expired_user": 6,
    "job_missing_variant": 5,
    "job_number_range": 5,
    "cfg_valuation_area": 5,
    "cfg_number_range_year": 5,
    "cfg_tax_code": 4,
    "cfg_account_determination": 4,
    "cfg_pricing_validity": 4,
    "auth_missing_value": 22,
    "idoc_missing_inbound": 6,
    "idoc_partner_inactive": 6,
    "idoc_wrong_process_code": 5,
    "idoc_message_type": 5,
    "md_plant_extension": 6,
    "md_vendor_payment_block": 6,
    "md_sales_area": 5,
    "md_vendor_central_block": 5,
}
N_ESCALATE = N_TICKETS - sum(PLAN.values())  # 10 (about 8%)
MISLEADING_SHARE = 0.2


# --------------------------------------------------------------------------- build


def build() -> tuple[World, dict[str, Case], dict[str, list[str]]]:
    rng = random.Random(SEED)
    w = World(rng)
    jobs: list[tuple[str, bool]] = [(name, False) for name, n in PLAN.items() for _ in range(n)]
    n_misleading = round(MISLEADING_SHARE * N_TICKETS)
    for i in rng.sample(range(len(jobs)), n_misleading):
        jobs[i] = (jobs[i][0], True)
    jobs += [(f"esc:{i % len(ESCALATIONS)}", False) for i in range(N_ESCALATE)]
    rng.shuffle(jobs)

    cases: dict[str, Case] = {}
    for n, (name, misleading) in enumerate(jobs, start=1):
        tid = f"T-{2000 + n}"
        if name.startswith("esc:"):
            cases[tid] = ESCALATIONS[int(name[4:])](w, False)
        else:
            cases[tid] = TEMPLATES[name][0](w, misleading)

    # Split: stratified by template, alternating dev/test after a seeded shuffle.
    by_template: dict[str, list[str]] = {}
    for tid, c in cases.items():
        by_template.setdefault(c.template, []).append(tid)
    # The alternation carries over between templates, so odd-sized groups balance out.
    split: dict[str, list[str]] = {"dev": [], "test": []}
    turn = 0
    for template in sorted(by_template):
        ids = sorted(by_template[template])
        rng.shuffle(ids)
        for tid in ids:
            split["dev" if turn % 2 == 0 else "test"].append(tid)
            turn += 1
    return w, cases, {k: sorted(v) for k, v in split.items()}


def validate(root: Path, w: World, cases: dict[str, Case]) -> list[str]:
    """Problems with the generated set; empty if every ticket is consistent."""
    tools = ToolBox(root / "landscape")
    problems: list[str] = []
    for tid, c in cases.items():
        if c.escalate:
            continue
        assert c.obj is not None
        table = c.obj.partition("/")[0]
        row_id = f"{w.prefix(table)}:{c.obj}"
        if tools.resolve(row_id) is None and tools.resolve(row_id + "#absent") is None:
            problems.append(
                f"{tid}: ground-truth object {c.obj} neither exists nor is provably absent"
            )
        fix = ProposedFix.model_validate(
            {"type": c.fix_type, "description": "expected", "change_set": c.change_set}
        )
        if c.fix_type not in {op.op for op in fix.change_set}:
            problems.append(f"{tid}: expected fix type {c.fix_type} not in its change set")
        for p in check_change_set(fix.change_set, tools.ls):
            problems.append(f"{tid}: expected fix fails the dry run: {p}")
        for marker in c.evidence:
            ev = w.marker_id(marker)
            if tools.resolve(ev) is None:
                problems.append(f"{tid}: key evidence {ev} does not resolve")
    return problems


def main() -> None:
    w, cases, split = build()
    w.write(OUT)
    tickets_dir = OUT / "tickets"
    tickets_dir.mkdir(parents=True, exist_ok=True)
    truth: dict[str, Any] = {}
    for tid, c in cases.items():
        ticket = {
            "id": tid,
            "title": c.title,
            "description": c.description,
            "reported_by": c.reported_by,
            "priority": c.priority,
            "system": c.system,
            "created_at": c.when.strftime("%Y-%m-%dT%H:%M:%S+05:30"),
        }
        (tickets_dir / f"{tid}.json").write_text(json.dumps(ticket, indent=2) + "\n")
        truth[tid] = {
            "root_cause_category": c.category,
            "root_cause_object": c.obj,
            "expected_fix_type": c.fix_type,
            "expected_change_set": c.change_set,
            "should_escalate": c.escalate,
            "misleading_symptom": c.misleading,
            "template": c.template,
            "key_evidence": [w.marker_id(m) for m in c.evidence],
        }
    problems = validate(OUT, w, cases)
    if problems:
        shutil.rmtree(OUT)
        raise SystemExit("generated set is inconsistent:\n" + "\n".join(problems))
    # The dependency map (blast radius) for both landscapes; validated as it is written.
    write_deps(OUT / "landscape", dependency_map())
    write_deps(LEGACY, dependency_map())
    # Cross-system tickets: their own seed and landscape (data/gen-cross).
    cross = cross_gen.generate(LEGACY, CROSS_OUT, dependency_map(CROSS_PROCESSES, CROSS_REFERENCES))
    (OUT / "ground_truth.json").write_text(
        json.dumps(
            {
                "_note": "Synthetic labels for the generated dev/test tickets. Only eval/ may read this file.",
                "seed": SEED,
                "tickets": truth,
            },
            indent=2,
        )
        + "\n"
    )
    legacy = sorted(p.stem for p in (REPO / "data" / "tickets").glob("T-*.json"))
    SPLITS.write_text(
        json.dumps(
            {
                "_note": "legacy = the original 25 tickets (data/); dev and test = generated (data/gen/); "
                "cross_dev and cross_test = cross-system tickets, risk_dev = high-risk "
                "fixes (data/gen-phase4/). "
                "Prompt examples and tuning may use dev and cross_dev only.",
                "seed": SEED,
                "legacy": legacy,
                **split,
                **cross,
            },
            indent=2,
        )
        + "\n"
    )
    n_mis = sum(c.misleading for c in cases.values())
    n_esc = sum(c.escalate for c in cases.values())
    print(
        f"{len(cases)} tickets ({len(split['dev'])} dev, {len(split['test'])} test), "
        f"{n_mis} misleading, {n_esc} to escalate; {len(cross['cross_dev'])} + "
        f"{len(cross['cross_test'])} cross-system, {len(cross['risk_dev'])} high-risk. Wrote {OUT.relative_to(REPO)}, "
        f"{CROSS_OUT.relative_to(REPO)} and {SPLITS.relative_to(REPO)}."
    )


if __name__ == "__main__":
    main()
