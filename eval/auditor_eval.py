"""Precision and recall of the config auditor on a seeded landscape variant.

    python eval/auditor_eval.py               # dev variant (seed 1): use this while tuning
    python eval/auditor_eval.py --split test  # held-out variant (seed 2): run once, at the end

The variant is a copy of the legacy landscape (data/landscape) with planted issues for
every rule, plus near misses that a rule must NOT report (a locked user no job runs as,
a fresh QAS import, adjacent number ranges, a 85%-used interval, an inactive partner
nobody sends from, a non-conflicting role pair, an expired role assignment...). The
labels exist only here in eval/.

Findings the base landscape already has are not labelled; they are listed apart and
left out of both rates:
- recall    = planted issues found / planted issues;
- precision = new findings that are planted issues / all new findings (decoys reported
  and any other new finding count against it).

Reports are written next to the replay reports, never overwritten, and listed in INDEX.md.
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
import sys
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

EVAL = Path(__file__).resolve().parent
REPO = EVAL.parent
sys.path.insert(0, str(REPO / "backend"))
sys.path.insert(0, str(EVAL))

from replay import REPORTS, git_commit, unique_stem  # noqa: E402
from report import write_index  # noqa: E402

from app.auditor import RULES, Finding, audit  # noqa: E402
from app.landscape import object_key  # noqa: E402

SEEDS = {"dev": 1, "test": 2}


@dataclass(frozen=True)
class Plant:
    rule: str
    object: str
    planted: bool  # True: a real issue to find; False: a near miss to leave alone
    what: str


class Variant:
    """A writable copy of the legacy landscape and the issues planted in it."""

    def __init__(self, root: Path, rng: random.Random) -> None:
        self.root, self.rng = root, rng
        self.plants: list[Plant] = []

    def _path(self, table: str) -> Path:
        (path,) = self.root.glob(f"*/{table}.json")
        return path

    def rows(self, table: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = json.loads(self._path(table).read_text())["rows"]
        return rows

    def save(self, table: str, rows: list[dict[str, Any]]) -> None:
        path = self._path(table)
        raw = json.loads(path.read_text())
        raw["rows"] = rows
        path.write_text(json.dumps(raw, indent=2))

    def plant(self, rule: str, obj: str, planted: bool, what: str) -> None:
        self.plants.append(Plant(rule, obj, planted, what))


def seed_variant(v: Variant) -> None:
    rng = v.rng
    # --- locked or expired job users
    users = v.rows("USR02")
    steps = v.rows("TBTCP")
    job_users = sorted({s["AUTHCKNAM"] for s in steps})
    by_name = {u["BNAME"]: u for u in users}
    fine = [n for n in job_users if n in by_name and by_name[n]["UFLAG"] == "0"]
    fine = [n for n in fine if by_name[n]["GLTGB"] >= "20261203"]
    locked, expired = rng.sample(fine, 2)
    by_name[locked]["UFLAG"] = "64"
    v.plant("locked_job_user", f"USR02/BNAME={locked}", True, "job user locked")
    by_name[expired]["GLTGB"] = "20261115"
    v.plant("locked_job_user", f"USR02/BNAME={expired}", True, "job user expired")
    idle = sorted(n for n in by_name if n not in job_users and by_name[n]["UFLAG"] == "0")
    decoy = rng.choice(idle)
    by_name[decoy]["UFLAG"] = "64"
    v.plant("locked_job_user", f"USR02/BNAME={decoy}", False, "locked user no job runs as")
    v.save("USR02", users)

    # --- inactive partners
    partners = v.rows("EDPP1")
    profiles = {p["SNDPRN"] for p in v.rows("EDP21")}
    active = sorted(
        (p for p in partners if p["STATUS"] == "A" and p["PARNUM"] in profiles),
        key=lambda p: p["PARNUM"],
    )
    p = rng.choice(active)
    p["STATUS"] = "I"
    v.plant("inactive_partner", object_key("EDPP1", _key(p, "PARNUM", "PARTYP")), True, "set I")
    partners.append({"PARNUM": "VEND_999001", "PARTYP": "LI", "STATUS": "I", "AGENT": "MMEDI"})
    v.plant(
        "inactive_partner",
        "EDPP1/PARNUM=VEND_999001,PARTYP=LI",
        False,
        "inactive partner with no profile or IDocs",
    )
    v.save("EDPP1", partners)

    # --- number ranges: one nearly full, one at 85% (below the warning), one full but old
    nriv = v.rows("NRIV")
    live = [r for r in nriv if r["TOYEAR"] == "2026" and int(r["NRLEVEL"] or 0) > 0]
    near, quiet = rng.sample(live, 2)
    for row, share in ((near, 0.95), (quiet, 0.85)):
        lo, hi = int(row["FROMNUMBER"]), int(row["TONUMBER"])
        row["NRLEVEL"] = str(lo + int((hi - lo) * share)).zfill(len(row["TONUMBER"]))
    v.plant("number_range", object_key("NRIV", _nkey(near)), True, "95% used")
    v.plant("number_range", object_key("NRIV", _nkey(quiet)), False, "85% used")
    old = next(r for r in nriv if r["TOYEAR"] == "2025")
    old["NRLEVEL"] = old["TONUMBER"]
    v.plant("number_range", object_key("NRIV", _nkey(old)), False, "full, but last year's")
    # --- conflicting settings: an overlapping interval, and an adjacent one that is fine
    base = rng.choice(live)
    lo, hi = int(base["FROMNUMBER"]), int(base["TONUMBER"])
    width = len(base["TONUMBER"])
    overlap = {**base, "NRRANGENR": "77", "FROMNUMBER": str(hi - 1000).zfill(width)}
    overlap.update(TONUMBER=str(hi + 100000).zfill(width), NRLEVEL="0")
    nriv.append(overlap)
    v.plant("conflicting_settings", object_key("NRIV", _nkey(overlap)), True, "overlap")
    adjacent = {**base, "SUBOBJECT": base["SUBOBJECT"] + "X", "NRRANGENR": "78"}
    nriv.append(adjacent)
    adjacent2 = {
        **adjacent,
        "NRRANGENR": "79",
        "FROMNUMBER": str(hi + 1).zfill(width),
        "TONUMBER": str(hi + 500000).zfill(width),
        "NRLEVEL": "0",
    }
    nriv.append(adjacent2)
    v.plant(
        "conflicting_settings", object_key("NRIV", _nkey(adjacent2)), False, "adjacent, no overlap"
    )
    v.save("NRIV", nriv)

    prices = v.rows("A305")
    src = rng.choice(
        sorted((r for r in prices if r["DATBI"] < "99991231"), key=lambda r: r["KNUMH"])
    )
    dup = {**src, "KNUMH": "0000099001", "DATAB": src["DATAB"], "KBETR": "999.00"}
    prices.append(dup)
    v.plant("conflicting_settings", "A305/KNUMH=0000099001", True, "second price, same dates")
    nxt = {**src, "KNUMH": "0000099002", "MATNR": src["MATNR"] + "-N"}
    nxt2 = {**nxt, "KNUMH": "0000099003", "DATAB": _next_day(src["DATBI"]), "DATBI": "99991231"}
    prices += [nxt, nxt2]
    v.plant("conflicting_settings", "A305/KNUMH=0000099003", False, "consecutive validity")
    v.save("A305", prices)

    # --- QAS drift: an old QAS-only transport; a fresh one and an imported one are fine
    e070 = v.rows("E070")
    e070 += [
        {
            "TRKORR": "DEVK909001",
            "AS4TEXT": "Tolerance group for new company code",
            "AS4USER": "TBAKER",
            "AS4DATE": "20261120",
            "OBJECTS": ["T001/BUKRS=1000"],
            "IMPORTED_QAS": "20261121",
            "IMPORTED_PRD": "",
        },
        {
            "TRKORR": "DEVK909002",
            "AS4TEXT": "Output type change",
            "AS4USER": "TBAKER",
            "AS4DATE": "20261202",
            "OBJECTS": [],
            "IMPORTED_QAS": "20261202",
            "IMPORTED_PRD": "",
        },
        {
            "TRKORR": "DEVK909003",
            "AS4TEXT": "Plant name",
            "AS4USER": "TBAKER",
            "AS4DATE": "20261110",
            "OBJECTS": [],
            "IMPORTED_QAS": "20261111",
            "IMPORTED_PRD": "20261112",
        },
    ]
    v.plant("qas_drift", "E070/TRKORR=DEVK909001", True, "QAS only for 12 days")
    v.plant("qas_drift", "E070/TRKORR=DEVK909002", False, "imported to QAS a day ago")
    v.plant("qas_drift", "E070/TRKORR=DEVK909003", False, "already in PRD")
    v.save("E070", e070)

    # --- segregation of duties
    agr = v.rows("AGR_USERS")
    held: dict[str, set[str]] = defaultdict(set)
    for r in agr:
        held[r["UNAME"]].add(r["AGR_NAME"])
    candidates = sorted(u for u in held if not held[u] & {"Z_FI_AP_CLERK", "Z_FI_PAYMENTS"})
    u1, u2, u3 = rng.sample(candidates, 3)
    for role in ("Z_FI_AP_CLERK", "Z_FI_PAYMENTS"):
        agr.append({"AGR_NAME": role, "UNAME": u1, "FROM_DAT": "20260101", "TO_DAT": "99991231"})
    v.plant("sod", f"USR02/BNAME={u1}", True, "AP clerk and payments")
    for role in ("Z_FI_AP_CLERK", "Z_FI_GL_ACCOUNTANT"):
        agr.append({"AGR_NAME": role, "UNAME": u2, "FROM_DAT": "20260101", "TO_DAT": "99991231"})
    v.plant("sod", f"USR02/BNAME={u2}", False, "two roles that are not a pair")
    agr.append(
        {"AGR_NAME": "Z_FI_AP_CLERK", "UNAME": u3, "FROM_DAT": "20250101", "TO_DAT": "99991231"}
    )
    agr.append(
        {"AGR_NAME": "Z_FI_PAYMENTS", "UNAME": u3, "FROM_DAT": "20250101", "TO_DAT": "20251231"}
    )
    v.plant("sod", f"USR02/BNAME={u3}", False, "the pair, but one assignment expired")
    v.save("AGR_USERS", agr)


def _key(row: dict[str, Any], *fields: str) -> dict[str, str]:
    return {f: str(row[f]) for f in fields}


def _nkey(row: dict[str, Any]) -> dict[str, str]:
    return _key(row, "OBJECT", "SUBOBJECT", "NRRANGENR", "TOYEAR")


def _next_day(yyyymmdd: str) -> str:
    return (datetime.strptime(yyyymmdd, "%Y%m%d") + timedelta(days=1)).strftime("%Y%m%d")


def evaluate(split: str) -> dict[str, Any]:
    """Seed the variant, audit base and variant, and score the new findings."""
    source = REPO / "data" / "landscape"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "landscape"
        shutil.copytree(source, root)
        v = Variant(root, random.Random(SEEDS[split]))
        seed_variant(v)
        base = {f.id: f for f in audit(source)}
        found = audit(root)
    new = [f for f in found if f.id not in base]
    planted = [p for p in v.plants if p.planted]
    decoys = [p for p in v.plants if not p.planted]

    def hit(p: Plant, fs: list[Finding]) -> bool:
        return any(f.rule == p.rule and f.object == p.object for f in fs)

    tp = [p for p in planted if hit(p, new)]
    fp_decoys = [p for p in decoys if hit(p, new)]
    matched = {(p.rule, p.object) for p in planted}
    other_fp = [f for f in new if (f.rule, f.object) not in matched]
    per_rule = []
    for rule in RULES:
        pl = [p for p in planted if p.rule == rule]
        nw = [f for f in new if f.rule == rule]
        tpr = [p for p in tp if p.rule == rule]
        per_rule.append(
            {
                "rule": rule,
                "planted": len(pl),
                "found": len(tpr),
                "new_findings": len(nw),
                "decoys": sum(p.rule == rule for p in decoys),
                "decoys_reported": sum(p.rule == rule for p in fp_decoys),
            }
        )
    return {
        "split": split,
        "seed": SEEDS[split],
        "base_findings": len(base),
        "new_findings": len(new),
        "planted": len(planted),
        "true_positives": len(tp),
        "decoys": len(decoys),
        "decoys_reported": [p.__dict__ for p in fp_decoys],
        "other_false_positives": [f.model_dump(include={"id", "rule", "object"}) for f in other_fp],
        "missed": [p.__dict__ for p in planted if p not in tp],
        "recall": round(len(tp) / len(planted), 3) if planted else None,
        "precision": round(len(tp) / len(new), 3) if new else None,
        "per_rule": per_rule,
    }


def render(result: dict[str, Any], meta: dict[str, Any]) -> str:
    r = result
    out = [
        f"# Config auditor: precision and recall ({r['split']} variant)",
        "",
        f"Commit `{meta['commit']}`, {meta['started']}. Seeded variant of the legacy landscape "
        f"(seed {r['seed']}); labels in eval/auditor_eval.py. Deterministic: no model is "
        "involved.",
        "",
        f"- Recall: **{_pct(r['true_positives'], r['planted'])}** of planted issues found.",
        f"- Precision: **{_pct(r['true_positives'], r['new_findings'])}** of new findings "
        "were planted issues.",
        f"- Near misses reported (false positives): {len(r['decoys_reported'])} of {r['decoys']}.",
        f"- Findings already in the base landscape (unlabelled, not counted): "
        f"{r['base_findings']}.",
        "",
        "| Rule | Planted | Found | New findings | Near misses | Near misses reported |",
        "|---|---|---|---|---|---|",
    ]
    for row in r["per_rule"]:
        out.append(
            f"| {row['rule']} | {row['planted']} | {row['found']} | {row['new_findings']} "
            f"| {row['decoys']} | {row['decoys_reported']} |"
        )
    if r["missed"]:
        out += ["", "Missed:", *[f"- {m['rule']} {m['object']} ({m['what']})" for m in r["missed"]]]
    if r["decoys_reported"] or r["other_false_positives"]:
        out += ["", "False positives:"]
        out += [f"- {d['rule']} {d['object']} ({d['what']})" for d in r["decoys_reported"]]
        out += [f"- {f['rule']} {f['object']}" for f in r["other_false_positives"]]
    out += [
        "",
        "The planted issues and near misses were written together with the rules, so this "
        "checks that each rule does what it says; it is not evidence about real landscapes.",
    ]
    return "\n".join(out) + "\n"


def _pct(n: int, d: int) -> str:
    return f"{100 * n / d:.0f}% ({n}/{d})" if d else "n/a"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    parser.add_argument("--no-report", action="store_true")
    args = parser.parse_args()
    result = evaluate(args.split)
    commit = git_commit()
    started = datetime.now(UTC)
    meta = {"commit": commit, "started": started.isoformat(timespec="seconds")}
    text = render(result, meta)
    print(text)
    if args.no_report:
        return
    REPORTS.mkdir(parents=True, exist_ok=True)
    stem = unique_stem(f"{started.strftime('%Y%m%dT%H%M%SZ')}-{commit}-auditor-{args.split}")
    (REPORTS / f"{stem}.md").write_text(text)
    (REPORTS / f"{stem}.auditor.json").write_text(
        json.dumps({"meta": {**meta, "kind": "auditor"}, "result": result}, indent=1) + "\n"
    )
    write_index(REPORTS)
    print(f"Report: {REPORTS / stem}.md")


if __name__ == "__main__":
    main()
