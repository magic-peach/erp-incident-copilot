"""Config auditor (AUDITOR=on): problems found in a landscape snapshot before a ticket.

    make audit                          # audit the runtime landscape, print findings
    python -m app.auditor --landscape data/landscape --json

Rules (thresholds and role pairs in ``config/auditor.toml``):

- ``qas_drift``: a transport is in QAS but not in PRD;
- ``conflicting_settings``: overlapping number-range intervals for the same object, or
  two prices valid on the same day for the same customer and material;
- ``sod``: a user holds both roles of a segregation-of-duties pair;
- ``locked_job_user``: a background job step runs as a locked, expired or missing user;
- ``inactive_partner``: an inactive EDI partner still has an inbound profile or recent IDocs;
- ``number_range``: an interval in use is close to its upper limit.

Each finding cites the rows it rests on (IDs the agent's tools resolve), says what it
affects, and may carry a fix. A fix is only a suggestion: it passes the same dry run as
an agent fix, and applying it goes through a ticket, a proposal and an approval.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import tomllib
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.config import REPO_ROOT, load_settings
from app.fixes.planner import check_change_set
from app.landscape import Landscape, Table, absent_evidence_id, object_key, parse_object_key
from app.models import ProposedFix, UpdateRow

RULES_FILE = REPO_ROOT / "config" / "auditor.toml"
Severity = Literal["low", "medium", "high"]
RULES = (
    "qas_drift",
    "conflicting_settings",
    "sod",
    "locked_job_user",
    "inactive_partner",
    "number_range",
)


class Finding(BaseModel):
    id: str
    rule: str
    severity: Severity
    object: str
    title: str
    detail: str
    impact: str
    citations: list[str]
    fix: ProposedFix | None = None
    data: dict[str, Any] = Field(default_factory=dict)


@dataclass(frozen=True)
class AuditRules:
    as_of: date
    qas_min_days: int
    nr_warn: float
    nr_high: float
    partner_recent_days: int
    sod: list[dict[str, Any]]

    @classmethod
    def load(cls, path: Path = RULES_FILE) -> AuditRules:
        raw = tomllib.loads(path.read_text())
        return cls(
            as_of=date.fromisoformat(raw["as_of"]),
            qas_min_days=int(raw["qas_drift"]["min_days"]),
            nr_warn=float(raw["number_range"]["warn"]),
            nr_high=float(raw["number_range"]["high"]),
            partner_recent_days=int(raw["partners"]["recent_days"]),
            sod=list(raw["sod"]),
        )


def _id(rule: str, obj: str) -> str:
    return "AUD-" + hashlib.sha1(f"{rule}|{obj}".encode()).hexdigest()[:8].upper()


def _day(value: str) -> date | None:
    try:
        return datetime.strptime(str(value), "%Y%m%d").date()
    except ValueError:
        return None


class Auditor:
    def __init__(self, ls: Landscape, rules: AuditRules | None = None) -> None:
        self.ls = ls
        self.rules = rules or AuditRules.load()

    # ------------------------------------------------------------------ helpers

    def _table(self, name: str) -> Table | None:
        try:
            return self.ls.load_table(name)
        except KeyError:
            return None

    def _rows(self, name: str) -> list[dict[str, Any]]:
        t = self._table(name)
        return t.rows if t else []

    def _row_id(self, t: Table, row: dict[str, Any]) -> str:
        return f"{t.prefix}:{object_key(t.name, t.key_of(row))}"

    def _object_id(self, obj: str) -> str | None:
        """Evidence ID for ``TABLE/K=V``: the row, or its provable absence; None if unknown."""
        try:
            name, key = parse_object_key(obj)
        except ValueError:  # e.g. a program (REPS/...), not a table row
            return None
        t = self._table(name)
        if t is None:
            return None
        row = t.find(key)
        if row is not None:
            return self._row_id(t, row)
        if set(key) == set(t.key):
            return absent_evidence_id(t.prefix, name, key)
        return None

    def _fix(self, description: str, op: UpdateRow) -> ProposedFix | None:
        fix = ProposedFix(type="update_row", description=description, change_set=[op])
        return None if check_change_set(fix.change_set, self.ls) else fix

    # ------------------------------------------------------------------ rules

    def run(self, only: set[str] | None = None) -> list[Finding]:
        out: list[Finding] = []
        for rule in RULES:
            if only is None or rule in only:
                out += getattr(self, rule)()
        order = {"high": 0, "medium": 1, "low": 2}
        return sorted(out, key=lambda f: (order[f.severity], f.rule, f.object))

    def qas_drift(self) -> list[Finding]:
        t = self._table("E070")
        out: list[Finding] = []
        for row in t.rows if t else []:
            qas = _day(row.get("IMPORTED_QAS", ""))
            if qas is None or row.get("IMPORTED_PRD"):
                continue
            days = (self.rules.as_of - qas).days
            if days < self.rules.qas_min_days:
                continue
            assert t is not None
            objects = [str(o) for o in row.get("OBJECTS") or []]
            cites = [self._row_id(t, row)] + [i for o in objects if (i := self._object_id(o))]
            obj = object_key("E070", t.key_of(row))
            out.append(
                Finding(
                    id=_id("qas_drift", obj),
                    rule="qas_drift",
                    severity="high" if days >= 7 else "medium",
                    object=obj,
                    title=f"Transport {row['TRKORR']} is in QAS but not in PRD",
                    detail=(
                        f"{row['TRKORR']} ({row.get('AS4TEXT', '')}) was imported to QAS on "
                        f"{qas.isoformat()}, {days} days before the snapshot, and not to PRD. "
                        f"It changes {', '.join(objects) or 'no listed objects'}."
                    ),
                    impact=(
                        "PRD runs without the change tested in QAS: postings or jobs that need "
                        "these objects can fail in PRD only."
                    ),
                    citations=cites,
                    data={"days": days, "objects": objects},
                )
            )
        return out

    def conflicting_settings(self) -> list[Finding]:
        out: list[Finding] = []
        nriv = self._table("NRIV")
        groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
        for row in nriv.rows if nriv else []:
            groups[(row["OBJECT"], row["SUBOBJECT"], row["TOYEAR"])].append(row)
        for (obj_name, sub, year), rows in sorted(groups.items()):
            rows = sorted(rows, key=lambda r: int(r["FROMNUMBER"] or 0))
            for a, b in pairwise(rows):
                if int(b["FROMNUMBER"]) <= int(a["TONUMBER"]):
                    assert nriv is not None
                    obj = object_key("NRIV", nriv.key_of(b))
                    out.append(
                        Finding(
                            id=_id("conflicting_settings", obj),
                            rule="conflicting_settings",
                            severity="high",
                            object=obj,
                            title=(
                                f"Number ranges {a['NRRANGENR']} and {b['NRRANGENR']} of "
                                f"{obj_name}/{sub or '-'} ({year}) overlap"
                            ),
                            detail=(
                                f"Interval {a['NRRANGENR']} runs {a['FROMNUMBER']}-{a['TONUMBER']} "
                                f"and {b['NRRANGENR']} starts at {b['FROMNUMBER']}."
                            ),
                            impact="Two documents can get the same number: posting fails with a "
                            "duplicate-key error once the intervals meet.",
                            citations=[self._row_id(nriv, a), self._row_id(nriv, b)],
                        )
                    )
        a305 = self._table("A305")
        prices: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
        for row in a305.rows if a305 else []:
            k = tuple(str(row.get(f, "")) for f in ("KSCHL", "VKORG", "VTWEG", "KUNNR", "MATNR"))
            prices[k].append(row)
        for k, rows in sorted(prices.items()):
            rows = sorted(rows, key=lambda r: r["DATAB"])
            for a, b in pairwise(rows):
                if b["DATAB"] <= a["DATBI"]:
                    assert a305 is not None
                    obj = object_key("A305", a305.key_of(b))
                    out.append(
                        Finding(
                            id=_id("conflicting_settings", obj),
                            rule="conflicting_settings",
                            severity="medium",
                            object=obj,
                            title=(
                                f"Two {k[0]} prices for customer {k[3]} and material {k[4]} "
                                "overlap in time"
                            ),
                            detail=(
                                f"{a['KNUMH']} is valid {a['DATAB']}-{a['DATBI']} and {b['KNUMH']} "
                                f"from {b['DATAB']}: {a['KBETR']} vs {b['KBETR']} {b['KONWA']}."
                            ),
                            impact="Which price a sales order gets depends on access order, not "
                            "on intent; invoices can go out at the wrong price.",
                            citations=[self._row_id(a305, a), self._row_id(a305, b)],
                        )
                    )
        return out

    def sod(self) -> list[Finding]:
        t = self._table("AGR_USERS")
        if t is None:
            return []
        today = self.rules.as_of.strftime("%Y%m%d")
        held: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        for row in t.rows:
            if str(row.get("TO_DAT") or "99991231") >= today:
                held[str(row["UNAME"])][str(row["AGR_NAME"])] = row
        out: list[Finding] = []
        for user in sorted(held):
            for pair in self.rules.sod:
                r1, r2 = pair["roles"]
                if r1 in held[user] and r2 in held[user]:
                    obj = f"USR02/BNAME={user}"
                    out.append(
                        Finding(
                            id=_id("sod", f"{obj}|{r1}|{r2}"),
                            rule="sod",
                            severity="high",
                            object=obj,
                            title=f"{user} holds both {r1} and {r2}",
                            detail=f"With both roles {user} {pair['why']}.",
                            impact="One person can complete a process that needs two; an audit "
                            "would flag it. Removing one role is a business decision.",
                            citations=[
                                self._row_id(t, held[user][r1]),
                                self._row_id(t, held[user][r2]),
                            ],
                            data={"roles": [r1, r2]},
                        )
                    )
        return out

    def locked_job_user(self) -> list[Finding]:
        steps, users = self._table("TBTCP"), self._table("USR02")
        if steps is None or users is None:
            return []
        today = self.rules.as_of.strftime("%Y%m%d")
        by_user: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for step in steps.rows:
            by_user[str(step.get("AUTHCKNAM", ""))].append(step)
        out: list[Finding] = []
        for name in sorted(by_user):
            if not name:
                continue
            user = users.find({"BNAME": name})
            jobs = sorted({str(s["JOBNAME"]) for s in by_user[name]})
            cites = [self._row_id(steps, s) for s in by_user[name]]
            fix: ProposedFix | None = None
            if user is None:
                problem = "does not exist"
                cites.append(absent_evidence_id(users.prefix, "USR02", {"BNAME": name}))
            elif str(user.get("UFLAG", "0")) != "0":
                problem = f"is locked (UFLAG {user['UFLAG']})"
                cites.append(self._row_id(users, user))
                fix = self._fix(
                    f"Unlock {name}",
                    UpdateRow(
                        table="USR02",
                        key={"BNAME": name},
                        field="UFLAG",
                        old=user["UFLAG"],
                        new="0",
                    ),
                )
            elif str(user.get("GLTGB") or "99991231") < today:
                problem = f"expired on {user['GLTGB']}"
                cites.append(self._row_id(users, user))
                fix = self._fix(
                    f"Extend the validity of {name}",
                    UpdateRow(
                        table="USR02",
                        key={"BNAME": name},
                        field="GLTGB",
                        old=user["GLTGB"],
                        new="99991231",
                    ),
                )
            else:
                continue
            obj = f"USR02/BNAME={name}"
            out.append(
                Finding(
                    id=_id("locked_job_user", obj),
                    rule="locked_job_user",
                    severity="high",
                    object=obj,
                    title=f"Job user {name} {problem}",
                    detail=f"{len(jobs)} job(s) run steps as {name}: {', '.join(jobs)}.",
                    impact=f"The next run of {', '.join(jobs)} will be cancelled.",
                    citations=cites,
                    fix=fix,
                    data={"jobs": jobs},
                )
            )
        return out

    def inactive_partner(self) -> list[Finding]:
        partners = self._table("EDPP1")
        if partners is None:
            return []
        profiles = self._table("EDP21")
        idocs = self._table("EDIDC")
        since = (self.rules.as_of - timedelta(days=self.rules.partner_recent_days)).strftime(
            "%Y%m%d"
        )
        out: list[Finding] = []
        for p in partners.rows:
            if str(p.get("STATUS")) == "A":
                continue
            num = str(p["PARNUM"])
            prof = [r for r in (profiles.rows if profiles else []) if r.get("SNDPRN") == num]
            recent = [
                r
                for r in (idocs.rows if idocs else [])
                if r.get("SNDPRN") == num and str(r.get("CREDAT", "")) >= since
            ]
            if not prof and not recent:
                continue
            cites = [self._row_id(partners, p)]
            cites += [self._row_id(profiles, r) for r in prof if profiles]
            cites += [f"idoc:{r['DOCNUM']}/EDIDC" for r in recent]
            obj = object_key("EDPP1", partners.key_of(p))
            out.append(
                Finding(
                    id=_id("inactive_partner", obj),
                    rule="inactive_partner",
                    severity="high" if recent else "medium",
                    object=obj,
                    title=f"Partner {num} is inactive but still in use",
                    detail=(
                        f"Status {p.get('STATUS')!r}; {len(prof)} inbound profile(s), "
                        f"{len(recent)} IDoc(s) in the last {self.rules.partner_recent_days} days."
                    ),
                    impact=f"Inbound IDocs from {num} stop with status 56 (partner not active).",
                    citations=cites,
                    fix=self._fix(
                        f"Activate partner {num}",
                        UpdateRow(
                            table="EDPP1",
                            key=partners.key_of(p),
                            field="STATUS",
                            old=p.get("STATUS"),
                            new="A",
                        ),
                    ),
                )
            )
        return out

    def number_range(self) -> list[Finding]:
        t = self._table("NRIV")
        out: list[Finding] = []
        years = {str(self.rules.as_of.year), "9999"}
        for row in t.rows if t else []:
            if str(row.get("TOYEAR")) not in years:
                continue
            lo, hi, level = (int(row[f] or 0) for f in ("FROMNUMBER", "TONUMBER", "NRLEVEL"))
            if hi <= lo or level == 0:
                continue
            used = (level - lo) / (hi - lo)
            if used < self.rules.nr_warn:
                continue
            assert t is not None
            obj = object_key("NRIV", t.key_of(row))
            left = max(hi - level, 0)
            out.append(
                Finding(
                    id=_id("number_range", obj),
                    rule="number_range",
                    severity="high" if used >= self.rules.nr_high else "medium",
                    object=obj,
                    title=(
                        f"Number range {row['OBJECT']}/{row['SUBOBJECT'] or '-'} "
                        f"{row['NRRANGENR']} is {used:.0%} used"
                    ),
                    detail=f"Level {row['NRLEVEL']} of {row['FROMNUMBER']}-{row['TONUMBER']}; "
                    f"{left} numbers left.",
                    impact="When it runs out, every document of this type fails to post.",
                    citations=[self._row_id(t, row)],
                    data={"used": round(used, 4), "left": left},
                )
            )
        return out


def audit(landscape_root: Path, rules: AuditRules | None = None) -> list[Finding]:
    return Auditor(Landscape(landscape_root), rules).run()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--landscape", type=Path, help="default: the runtime landscape")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    root = args.landscape or load_settings().landscape_runtime
    if not root.exists():
        root = load_settings().landscape_source
    findings = audit(root)
    if args.json:
        print(json.dumps([f.model_dump() for f in findings], indent=2))
        return
    print(f"{len(findings)} findings in {root}")
    for f in findings:
        fix = " [fix available]" if f.fix else ""
        print(f"{f.id} {f.severity:<6} {f.rule:<20} {f.title}{fix}")
        print(f"    {f.impact}")
        print(f"    cites: {', '.join(f.citations)}")


if __name__ == "__main__":
    main()
