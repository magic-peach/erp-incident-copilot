"""Cross-system tickets: a symptom in one system, the cause in another.

Called by ``generate.py``; writes ``data/gen-phase4/`` (tickets, landscape, labels) and
the ``cross_dev``/``cross_test`` lists in ``data/splits.json``, plus the high-risk
``risk_dev`` tickets from ``risk_gen.py`` in the same landscape. It has its own seed, so
the dev and test sets in ``data/gen/`` are unchanged.

The landscape is a copy of the legacy one (S4-PRD) plus two connected systems:

- PLAN, a planning system (``planning/``): PLAN_LOCMAP maps planning locations to S4
  plants, PLAN_PARAM holds run parameters per planning area, PLAN_RUNLOG is its run log;
- WMS, a warehouse system (``wms/``): WMS_WHSE maps warehouses to S4 plants, WMS_QUEUE
  holds the outbound queues to S4, WMS_MSGLOG is its message log.

Templates (root-cause system first):

- ``x_wms_whse_missing`` (WMS): a new warehouse has no plant assignment, so its goods
  receipts never reach S4. Fix: insert the WMS_WHSE row.
- ``x_wms_queue_stopped`` (WMS): the goods-movement queue to S4 was stopped. Fix:
  set WMS_QUEUE.ACTIVE back to X.
- ``x_plan_locmap_wrong`` (PLAN): a planning location maps to the wrong S4 plant, so
  planned orders land there. Fix: correct PLAN_LOCMAP.WERKS.
- ``x_plan_horizon_zero`` (PLAN): the planning horizon was set to 0, so no planned
  orders reach S4. Fix: restore PLAN_PARAM.VALUE.
- ``x_s4_marc_missing`` (S4-PRD, reported in WMS): WMS rejects a material that is
  not extended to the plant in S4. Fix: insert the MARC row in S4, not in WMS.

Every fix changes only the root-cause system. About a quarter of the tickets blame
the wrong system, and decoy log lines point at unrelated queues and areas.
"""

from __future__ import annotations

import json
import random
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

SEED = 20261206
PLAN = {
    "x_wms_whse_missing": 5,
    "x_wms_queue_stopped": 5,
    "x_plan_locmap_wrong": 5,
    "x_plan_horizon_zero": 5,
    "x_s4_marc_missing": 4,
}
MISLEADING_SHARE = 0.25
FIRST_ID = 3001
SNAPSHOT = datetime(2026, 12, 3, 6, 0, 0)
CITIES = ["Nashik", "Indore", "Kochi", "Vadodara", "Nagpur", "Mysuru", "Rajkot", "Hosur", "Vizag"]
PEOPLE = ["RKAPOOR", "SNAIR", "AVERMA", "PDAS", "MGUPTA", "KRAO", "TJOSHI", "NPILLAI"]

TABLES: dict[str, dict[str, Any]] = {
    "PLAN_LOCMAP": {
        "folder": "planning",
        "description": "Planning location to S4 plant (planning system PLAN)",
        "key": ["LOCID"],
    },
    "PLAN_PARAM": {
        "folder": "planning",
        "description": "Planning run parameters per planning area (PLAN)",
        "key": ["PAREA", "PARAM"],
    },
    "PLAN_RUNLOG": {
        "folder": "planning",
        "description": "Planning run log (PLAN, read-only)",
        "key": ["RUNID"],
    },
    "WMS_WHSE": {
        "folder": "wms",
        "description": "Warehouse to S4 plant assignment (warehouse system WMS)",
        "key": ["LGNUM"],
    },
    "WMS_QUEUE": {
        "folder": "wms",
        "description": "Outbound message queues from WMS to S4 (WMS)",
        "key": ["QNAME"],
    },
    "WMS_MSGLOG": {
        "folder": "wms",
        "description": "WMS message log (read-only)",
        "key": ["MSGID"],
    },
}


@dataclass
class XCase:
    template: str
    category: str
    title: str
    description: str
    reported_by: str
    when: datetime
    obj: str
    fix_type: str
    change_set: list[dict[str, Any]]
    symptom_system: str
    root_system: str
    misleading: bool = False
    evidence: list[str] = field(default_factory=list)
    system: str = "S4-PRD"
    priority: str = "P2"


class Cross:
    """The cross-system landscape being built."""

    def __init__(self, legacy: Path, rng: random.Random) -> None:
        self.rng = rng
        self.legacy = legacy
        self.tables: dict[str, dict[str, Any]] = {}
        self.folders: dict[str, str] = {}
        for path in sorted(legacy.glob("*/*.json")):
            raw = json.loads(path.read_text())
            if "rows" in raw:
                self.tables[raw["table"]] = raw
                self.folders[raw["table"]] = path.parent.name
        for name, meta in TABLES.items():
            self.tables[name] = {
                "table": name,
                "description": meta["description"],
                "key": meta["key"],
                "rows": [],
            }
            self.folders[name] = meta["folder"]
        self.su53: dict[str, Any] = json.loads((legacy / "auth" / "su53.json").read_text())
        self.counters: dict[str, int] = {}
        self.used: set[str] = set()
        self._background()

    def rows(self, table: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = self.tables[table]["rows"]
        return rows

    def add(self, table: str, row: dict[str, Any]) -> dict[str, Any]:
        self.rows(table).append(row)
        return row

    def next(self, name: str, start: int) -> int:
        self.counters[name] = self.counters.get(name, start - 1) + 1
        return self.counters[name]

    def fresh(self, make: Any) -> str:
        for _ in range(1000):
            v = str(make())
            if v not in self.used:
                self.used.add(v)
                return v
        raise RuntimeError("no fresh value")

    def msg(self, when: datetime, qname: str, ref: str, status: str, text: str) -> str:
        n = self.next("msg", 5000001)
        self.add(
            "WMS_MSGLOG",
            {
                "MSGID": f"{n:010d}",
                "MSGDATE": when.strftime("%Y%m%d"),
                "MSGTIME": when.strftime("%H:%M:%S"),
                "QNAME": qname,
                "REF": ref,
                "STATUS": status,
                "TEXT": text,
            },
        )
        return f"wms:WMS_MSGLOG/MSGID={n:010d}"

    def run(self, when: datetime, parea: str, text: str) -> str:
        n = self.next("run", 70001)
        self.add(
            "PLAN_RUNLOG",
            {"RUNID": f"R{n}", "RUNDATE": when.strftime("%Y%m%d"), "PAREA": parea, "TEXT": text},
        )
        return f"plan:PLAN_RUNLOG/RUNID=R{n}"

    def cdhdr(
        self,
        when: datetime,
        user: str,
        tcode: str,
        table: str,
        key: str,
        fname: str,
        old: str,
        new: str,
    ) -> str:
        nr = f"{self.next('changenr', 790001):010d}"
        self.add(
            "CDHDR",
            {
                "CHANGENR": nr,
                "UDATE": when.strftime("%Y%m%d"),
                "UTIME": when.strftime("%H:%M:%S"),
                "USERNAME": user,
                "TCODE": tcode,
                "TABNAME": table,
                "TABKEY": key,
                "CHNGIND": "U",
                "FNAME": fname,
                "VALUE_OLD": old,
                "VALUE_NEW": new,
                "NOTE": "",
            },
        )
        return f"config:CDHDR/CHANGENR={nr}"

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

    def user(self, kind: str = "A", cls: str = "BUSINESS") -> str:
        name = self.fresh(
            lambda: (
                f"{self.rng.choice('ABDGHKMNPRSTV')}{self.rng.choice(['SETH', 'KHAN', 'DUTTA', 'BHAT', 'SEN', 'RANA', 'JAIN', 'LAL'])}{self.rng.randint(1, 99)}"
                if kind == "A"
                else f"BATCH_X{self.rng.randint(10, 99)}"
            )
        )
        self.add(
            "USR02",
            {
                "BNAME": name,
                "USTYP": kind,
                "UFLAG": "0",
                "GLTGV": "20200101",
                "GLTGB": "99991231",
                "CLASS": cls,
            },
        )
        return name

    def plant(self) -> str:
        werks = self.fresh(lambda: str(self.rng.randint(13, 39) * 100))
        self.add(
            "T001W",
            {
                "WERKS": werks,
                "NAME1": f"{self.rng.choice(CITIES)} DC {werks}",
                "BWKEY": "1000",
                "LAND1": "IN",
            },
        )
        return werks

    def _background(self) -> None:
        """Healthy rows and log lines for the plants the legacy landscape already has."""
        rng = self.rng
        start = SNAPSHOT - timedelta(days=12)
        for i, werks in enumerate(["1000", "1100", "1200"]):
            lgnum = f"{100 + 10 * i}"
            self.used.add(lgnum)
            self.add("WMS_WHSE", {"LGNUM": lgnum, "WERKS": werks, "NAME": f"Main store {werks}"})
            for kind, mestyp in (("GM", "WMMBXY"), ("SC", "SHPCON")):
                self.add(
                    "WMS_QUEUE",
                    {
                        "QNAME": f"{kind}_{werks}",
                        "TARGET": "S4-PRD",
                        "MESTYP": mestyp,
                        "ACTIVE": "X",
                        "CHANGED_BY": "WMSADMIN",
                        "CHANGED_ON": "20260115",
                    },
                )
            loc = f"L-{werks}"
            self.add("PLAN_LOCMAP", {"LOCID": loc, "WERKS": werks, "ACTIVE": "X"})
        for parea in ("PA-FG", "PA-RAW"):
            for param, value in (("HORIZON_DAYS", "90"), ("PUBLISH", "S4-PRD"), ("LOTSIZE", "EX")):
                self.add(
                    "PLAN_PARAM",
                    {
                        "PAREA": parea,
                        "PARAM": param,
                        "VALUE": value,
                        "CHANGED_BY": "PLANADMIN",
                        "CHANGED_ON": "20260301",
                    },
                )
        for d in range(12):
            day = start + timedelta(days=d)
            for parea in ("PA-FG", "PA-RAW"):
                self.run(
                    day.replace(hour=2),
                    parea,
                    f"Run finished: {rng.randint(20, 60)} planned orders published to S4-PRD "
                    f"(horizon 90 days, 3 locations).",
                )
            for werks in ("1000", "1100", "1200"):
                t = day.replace(hour=rng.randint(7, 20), minute=rng.randint(0, 59))
                self.msg(
                    t,
                    f"GM_{werks}",
                    f"{rng.randint(4900000000, 4999999999)}",
                    "S",
                    f"Goods movement posted in S4-PRD for plant {werks}.",
                )

    def decoy(self, when: datetime) -> list[str]:
        """An unrelated, already resolved error: a misleading ticket's red herring."""
        werks = self.rng.choice(["1000", "1100", "1200"])
        t = when - timedelta(hours=self.rng.randint(5, 30))
        return [
            self.msg(
                t, f"SC_{werks}", "-", "E", f"Connection to S4-PRD lost for queue SC_{werks}."
            ),
            self.msg(
                t + timedelta(minutes=4),
                f"SC_{werks}",
                "-",
                "S",
                f"Connection restored, queue SC_{werks} resumed.",
            ),
        ]

    def write(self, root: Path) -> None:
        land = root / "landscape"
        shutil.copytree(self.legacy, land)
        for name, raw in self.tables.items():
            path = land / self.folders[name] / f"{name}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n")
        (land / "auth" / "su53.json").write_text(json.dumps(self.su53, indent=2) + "\n")


def _when(rng: random.Random) -> datetime:
    day = SNAPSHOT - timedelta(days=rng.randint(1, 8))
    return day.replace(hour=rng.randint(7, 19), minute=rng.randint(0, 59), second=0)


def _key_id(prefix: str, table: str, key: dict[str, str]) -> str:
    return f"{prefix}:{table}/" + ",".join(f"{k}={key[k]}" for k in sorted(key))


# --------------------------------------------------------------------------- templates


def x_wms_whse_missing(c: Cross, misleading: bool) -> XCase:
    rng = c.rng
    werks = c.plant()
    lgnum = c.fresh(lambda: str(rng.randint(70, 99) * 10 + 2))
    when = _when(rng)
    q = f"GM_{werks}"
    c.add(
        "WMS_QUEUE",
        {
            "QNAME": q,
            "TARGET": "S4-PRD",
            "MESTYP": "WMMBXY",
            "ACTIVE": "X",
            "CHANGED_BY": "WMSADMIN",
            "CHANGED_ON": (when - timedelta(days=9)).strftime("%Y%m%d"),
        },
    )
    deliveries = [str(rng.randint(180000000, 189999999)) for _ in range(3)]
    errs = [
        c.msg(
            when + timedelta(minutes=7 * i),
            q,
            dl,
            "E",
            f"Goods receipt for inbound delivery {dl} not sent: warehouse {lgnum} has no plant "
            "assignment.",
        )
        for i, dl in enumerate(deliveries)
    ]
    evidence = [*errs[:1], _key_id("wms", "WMS_WHSE", {"LGNUM": lgnum}) + "#absent"]
    evidence.append(_key_id("config", "T001W", {"WERKS": werks}))
    title = f"No goods receipts in plant {werks} from the new warehouse {lgnum}"
    desc = (
        f"Since go-live of warehouse {lgnum} for plant {werks}, inbound deliveries "
        f"(e.g. {deliveries[0]}) are put away in the warehouse but never get a goods receipt "
        "in S4."
    )
    if misleading:
        c.decoy(when)
        title = f"S4 not posting goods receipts for plant {werks}?"
        desc = (
            f"Goods receipts for plant {werks} are missing in S4 again. I think the S4 "
            f"interface is down like last time. Delivery {deliveries[0]} for example."
        )
    key = {"LGNUM": lgnum}
    return XCase(
        "x_wms_whse_missing",
        "config",
        title,
        desc,
        rng.choice(PEOPLE),
        when + timedelta(hours=2),
        f"WMS_WHSE/LGNUM={lgnum}",
        "insert_row",
        [
            {
                "op": "insert_row",
                "table": "WMS_WHSE",
                "key": key,
                "values": {"WERKS": werks, "NAME": f"Warehouse {lgnum}"},
            }
        ],
        "S4-PRD",
        "WMS",
        misleading,
        evidence,
    )


def x_wms_queue_stopped(c: Cross, misleading: bool) -> XCase:
    rng = c.rng
    werks = c.plant()
    lgnum = c.fresh(lambda: str(rng.randint(40, 69) * 10 + 4))
    c.add("WMS_WHSE", {"LGNUM": lgnum, "WERKS": werks, "NAME": f"Warehouse {lgnum}"})
    when = _when(rng)
    who = rng.choice(PEOPLE)
    q = f"GM_{werks}"
    stopped = when - timedelta(days=rng.randint(1, 3), hours=3)
    c.add(
        "WMS_QUEUE",
        {
            "QNAME": q,
            "TARGET": "S4-PRD",
            "MESTYP": "WMMBXY",
            "ACTIVE": "",
            "CHANGED_BY": who,
            "CHANGED_ON": stopped.strftime("%Y%m%d"),
        },
    )
    stop = c.msg(stopped, q, "-", "W", f"Queue {q} stopped by {who} (maintenance window).")
    waiting = c.msg(
        when,
        q,
        "-",
        "W",
        f"{rng.randint(15, 90)} messages waiting in queue {q}: queue is not active.",
    )
    evidence = [_key_id("wms", "WMS_QUEUE", {"QNAME": q}), stop, waiting]
    title = f"Stock movements from the warehouse missing in plant {werks}"
    desc = (
        f"Goods issues and transfers done in the warehouse for plant {werks} have not shown up "
        f"in S4 since {stopped.date().isoformat()}. Stock in S4 is wrong."
    )
    if misleading:
        c.decoy(when)
        title = f"Plant {werks} stock wrong - posting period closed?"
        desc = (
            f"Stock for plant {werks} in S4 does not match the warehouse since "
            f"{stopped.date().isoformat()}. Maybe the posting period is closed?"
        )
    return XCase(
        "x_wms_queue_stopped",
        "interface",
        title,
        desc,
        rng.choice(PEOPLE),
        when + timedelta(hours=1),
        f"WMS_QUEUE/QNAME={q}",
        "update_row",
        [
            {
                "op": "update_row",
                "table": "WMS_QUEUE",
                "key": {"QNAME": q},
                "field": "ACTIVE",
                "old": "",
                "new": "X",
            }
        ],
        "S4-PRD",
        "WMS",
        misleading,
        evidence,
    )


def x_plan_locmap_wrong(c: Cross, misleading: bool) -> XCase:
    rng = c.rng
    werks = c.plant()
    wrong = rng.choice(["1000", "1100", "1200"])
    loc = f"L-{werks}"
    c.add("PLAN_LOCMAP", {"LOCID": loc, "WERKS": wrong, "ACTIVE": "X"})
    when = _when(rng)
    parea = "PA-FG"
    runs = [
        c.run(
            (when - timedelta(days=d)).replace(hour=2),
            parea,
            f"Location {loc}: {rng.randint(5, 25)} planned orders published to S4-PRD plant "
            f"{wrong}.",
        )
        for d in (1, 0)
    ]
    matnr = rng.choice(["FG-220", "FG-310"])
    evidence = [_key_id("plan", "PLAN_LOCMAP", {"LOCID": loc}), runs[-1]]
    evidence.append(_key_id("config", "T001W", {"WERKS": werks}))
    title = f"Planned orders for plant {werks} show up in plant {wrong}"
    desc = (
        f"The new plant {werks} has no planned orders for {matnr} in MD04, but plant {wrong} "
        "suddenly has extra ones from the planning system."
    )
    if misleading:
        title = f"MRP in plant {werks} not working - material {matnr} not extended?"
        desc = (
            f"MD04 for {matnr} in plant {werks} is empty. Is {matnr} maybe not extended to {werks}?"
        )
    return XCase(
        "x_plan_locmap_wrong",
        "config",
        title,
        desc,
        rng.choice(PEOPLE),
        when + timedelta(hours=5),
        f"PLAN_LOCMAP/LOCID={loc}",
        "update_row",
        [
            {
                "op": "update_row",
                "table": "PLAN_LOCMAP",
                "key": {"LOCID": loc},
                "field": "WERKS",
                "old": wrong,
                "new": werks,
            }
        ],
        "S4-PRD",
        "PLAN",
        misleading,
        evidence,
    )


def x_plan_horizon_zero(c: Cross, misleading: bool) -> XCase:
    rng = c.rng
    parea = c.fresh(lambda: f"PA-{rng.choice(['SP', 'PK', 'EX', 'IM', 'CO'])}{rng.randint(1, 9)}")
    werks = rng.choice(["1000", "1100", "1200"])
    horizon = rng.choice(["60", "90", "120"])
    when = _when(rng)
    who = rng.choice(PEOPLE)
    changed = when - timedelta(days=rng.randint(1, 3))
    for param, value in (("HORIZON_DAYS", "0"), ("PUBLISH", "S4-PRD"), ("LOTSIZE", "EX")):
        c.add(
            "PLAN_PARAM",
            {
                "PAREA": parea,
                "PARAM": param,
                "VALUE": value,
                "CHANGED_BY": who if param == "HORIZON_DAYS" else "PLANADMIN",
                "CHANGED_ON": changed.strftime("%Y%m%d") if param == "HORIZON_DAYS" else "20260301",
            },
        )
    before = c.run(
        (changed - timedelta(days=1)).replace(hour=2),
        parea,
        f"Run finished: {rng.randint(10, 40)} planned orders published to S4-PRD plant {werks} "
        f"(horizon {horizon} days, 1 location).",
    )
    after = c.run(
        when.replace(hour=2),
        parea,
        "Run finished: 0 planned orders published to S4-PRD (horizon 0 days, 1 location).",
    )
    evidence = [_key_id("plan", "PLAN_PARAM", {"PAREA": parea, "PARAM": "HORIZON_DAYS"}), after]
    evidence.append(before)
    title = f"No planned orders from planning area {parea} since {changed.date().isoformat()}"
    desc = (
        f"MRP controllers in plant {werks} see no new planned orders for planning area {parea} "
        f"since {changed.date().isoformat()}. Before that they came every night."
    )
    if misleading:
        c.decoy(when)
        title = f"Night batch for plant {werks} failing?"
        desc = (
            f"Since {changed.date().isoformat()} plant {werks} gets no planned orders in the "
            "morning. Probably the night batch job in S4 failed."
        )
    return XCase(
        "x_plan_horizon_zero",
        "config",
        title,
        desc,
        rng.choice(PEOPLE),
        when + timedelta(hours=4),
        f"PLAN_PARAM/PARAM=HORIZON_DAYS,PAREA={parea}",
        "update_row",
        [
            {
                "op": "update_row",
                "table": "PLAN_PARAM",
                "key": {"PAREA": parea, "PARAM": "HORIZON_DAYS"},
                "field": "VALUE",
                "old": "0",
                "new": horizon,
            }
        ],
        "S4-PRD",
        "PLAN",
        misleading,
        evidence,
    )


def x_s4_marc_missing(c: Cross, misleading: bool) -> XCase:
    rng = c.rng
    werks = c.plant()
    lgnum = c.fresh(lambda: str(rng.randint(40, 69) * 10 + 6))
    c.add("WMS_WHSE", {"LGNUM": lgnum, "WERKS": werks, "NAME": f"Warehouse {lgnum}"})
    q = f"GM_{werks}"
    c.add(
        "WMS_QUEUE",
        {
            "QNAME": q,
            "TARGET": "S4-PRD",
            "MESTYP": "WMMBXY",
            "ACTIVE": "X",
            "CHANGED_BY": "WMSADMIN",
            "CHANGED_ON": "20260115",
        },
    )
    matnr = c.fresh(lambda: f"FG-{rng.randint(4000, 4999)}")
    c.add(
        "MARA",
        {
            "MATNR": matnr,
            "MTART": "FERT",
            "MAKTX": f"Pump set {matnr[3:]}",
            "MEINS": "EA",
            "LVORM": "",
        },
    )
    sibling = {
        "MATNR": matnr,
        "WERKS": "1000",
        "DISMM": "PD",
        "BESKZ": "E",
        "BKLAS": "7920",
        "LVORM": "",
    }
    c.add("MARC", sibling)
    when = _when(rng)
    err = c.msg(
        when,
        q,
        matnr,
        "E",
        f"Putaway posting for material {matnr} rejected by S4-PRD: material {matnr} is not "
        f"maintained in plant {werks}.",
    )
    key = {"MATNR": matnr, "WERKS": werks}
    evidence = [err, _key_id("md", "MARC", key) + "#absent"]
    title = f"WMS cannot put away {matnr} in warehouse {lgnum}"
    desc = (
        f"Putaway of {matnr} in warehouse {lgnum} fails in WMS with an error from S4. Other "
        "materials work."
    )
    if misleading:
        c.decoy(when)
        title = f"WMS error for {matnr} - warehouse {lgnum} setup wrong?"
        desc = (
            f"WMS keeps rejecting {matnr} in warehouse {lgnum}. Maybe the new warehouse is not "
            "set up correctly in WMS?"
        )
    return XCase(
        "x_s4_marc_missing",
        "master_data",
        title,
        desc,
        rng.choice(PEOPLE),
        when + timedelta(hours=3),
        f"MARC/MATNR={matnr},WERKS={werks}",
        "insert_row",
        [
            {
                "op": "insert_row",
                "table": "MARC",
                "key": key,
                "values": {k: v for k, v in sibling.items() if k not in key},
            }
        ],
        "WMS",
        "S4-PRD",
        misleading,
        evidence,
        system="WMS",
    )


TEMPLATES = {
    "x_wms_whse_missing": x_wms_whse_missing,
    "x_wms_queue_stopped": x_wms_queue_stopped,
    "x_plan_locmap_wrong": x_plan_locmap_wrong,
    "x_plan_horizon_zero": x_plan_horizon_zero,
    "x_s4_marc_missing": x_s4_marc_missing,
}


def build(legacy: Path) -> tuple[Cross, dict[str, XCase], dict[str, list[str]]]:
    rng = random.Random(SEED)
    c = Cross(legacy, rng)
    jobs = [(name, False) for name, n in PLAN.items() for _ in range(n)]
    for i in rng.sample(range(len(jobs)), round(MISLEADING_SHARE * len(jobs))):
        jobs[i] = (jobs[i][0], True)
    rng.shuffle(jobs)
    cases = {f"T-{FIRST_ID + n}": TEMPLATES[name](c, mis) for n, (name, mis) in enumerate(jobs)}
    by_template: dict[str, list[str]] = {}
    for tid, case in cases.items():
        by_template.setdefault(case.template, []).append(tid)
    split: dict[str, list[str]] = {"cross_dev": [], "cross_test": []}
    turn = 0
    for template in sorted(by_template):
        ids = sorted(by_template[template])
        rng.shuffle(ids)
        for tid in ids:
            split["cross_dev" if turn % 2 == 0 else "cross_test"].append(tid)
            turn += 1
    return c, cases, {k: sorted(v) for k, v in split.items()}


def validate(root: Path, cases: dict[str, XCase]) -> list[str]:
    """The same checks as the main set, plus: the fix stays in the root-cause system."""
    from app.agent.tools import ToolBox
    from app.fixes.planner import check_change_set, system_problems
    from app.landscape import system_of
    from app.models import ProposedFix

    tools = ToolBox(root / "landscape")
    problems: list[str] = []
    for tid, case in cases.items():
        table = case.obj.partition("/")[0]
        prefix = tools.ls.load_table(table).prefix
        row_id = f"{prefix}:{case.obj}"
        if tools.resolve(row_id) is None and tools.resolve(row_id + "#absent") is None:
            problems.append(f"{tid}: object {case.obj} neither exists nor is provably absent")
        if system_of(table) != case.root_system:
            problems.append(f"{tid}: object {case.obj} is not in {case.root_system}")
        fix = ProposedFix.model_validate(
            {"type": case.fix_type, "description": "expected", "change_set": case.change_set}
        )
        problems += [f"{tid}: {p}" for p in check_change_set(fix.change_set, tools.ls)]
        problems += [f"{tid}: {p}" for p in system_problems(case.obj, fix.change_set)]
        for ev in case.evidence:
            if tools.resolve(ev) is None:
                problems.append(f"{tid}: key evidence {ev} does not resolve")
    return problems


def _check_high_risk(root: Path, risk: dict[str, XCase]) -> list[str]:
    """Each risk_dev ticket's labelled fix must be high risk under the documented rules."""
    from app.deps import DependencyMap, Rules, blast_radius
    from app.landscape import Landscape
    from app.models import ProposedFix

    land = root / "landscape"
    problems = []
    for tid, case in risk.items():
        fix = ProposedFix.model_validate(
            {"type": case.fix_type, "description": "-", "change_set": case.change_set}
        )
        br = blast_radius(fix.change_set, Landscape(land), DependencyMap.load(land), Rules.load())
        if br.level != "high":
            problems.append(f"{tid}: expected fix is {br.level} risk, not high ({br.reasons})")
    return problems


def generate(legacy: Path, out: Path, deps: dict[str, Any]) -> dict[str, list[str]]:
    """Write ``out`` (tickets, landscape, dependency map, labels); returns the split lists."""
    from deps_map import write_deps
    from risk_gen import build_risk

    c, cases, split = build(legacy)
    risk = build_risk(c)
    split["risk_dev"] = sorted(risk)
    if out.exists():
        shutil.rmtree(out)
    c.write(out)
    write_deps(out / "landscape", deps)
    tickets = out / "tickets"
    tickets.mkdir(parents=True)
    truth: dict[str, Any] = {}
    for tid, case in {**cases, **risk}.items():
        ticket = {
            "id": tid,
            "title": case.title,
            "description": case.description,
            "reported_by": case.reported_by,
            "priority": case.priority,
            "system": case.system,
            "created_at": case.when.strftime("%Y-%m-%dT%H:%M:%S+05:30"),
        }
        (tickets / f"{tid}.json").write_text(json.dumps(ticket, indent=2) + "\n")
        truth[tid] = {
            "root_cause_category": case.category,
            "root_cause_object": case.obj,
            "expected_fix_type": case.fix_type,
            "expected_change_set": case.change_set,
            "should_escalate": False,
            "misleading_symptom": case.misleading,
            "template": case.template,
            "key_evidence": case.evidence,
        }
        if tid in cases:
            truth[tid]["symptom_system"] = case.symptom_system
            truth[tid]["root_system"] = case.root_system
        else:
            truth[tid]["high_risk"] = True
    problems = validate(out, {**cases, **risk}) + _check_high_risk(out, risk)
    if problems:
        shutil.rmtree(out)
        raise SystemExit("cross-system set is inconsistent:\n" + "\n".join(problems))
    (out / "ground_truth.json").write_text(
        json.dumps(
            {
                "_note": "Synthetic labels for the cross-system tickets. Only eval/ may read this.",
                "seed": SEED,
                "tickets": truth,
            },
            indent=2,
        )
        + "\n"
    )
    return split
