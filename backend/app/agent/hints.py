"""Near-miss hints for lookups that find nothing (TOOL_HINTS=on).

A model that guesses a job name, a key value or a user name slightly wrong gets
"no log" or "no row" and often gives up. These helpers turn a miss into a note
that names what *does* exist nearby, so the model can retry precisely.

Hints are notes only: they never create an evidence record, so nothing in them
can be cited, and the rule that only a full-key lookup proves a row is missing
is untouched. Everything here reads the landscape; nothing writes.
"""

from __future__ import annotations

import difflib
import re
from typing import Any

from app.landscape import Landscape, Table

MAX_HINTS = 5


def similarity(a: str, b: str) -> float:
    """0..1 string similarity, case-insensitive; a containment counts as close."""
    a, b = a.upper(), b.upper()
    if not a or not b:
        return 0.0
    ratio = difflib.SequenceMatcher(None, a, b).ratio()
    if a in b or b in a:
        ratio = max(ratio, 0.8)
    return ratio


def _key_text(key: dict[str, str]) -> str:
    return ",".join(f"{k}={v}" for k, v in sorted(key.items()))


def nearest_keys(table: Table, wanted: dict[str, str], limit: int = MAX_HINTS) -> list[str]:
    """Keys of existing rows closest to ``wanted``: shared key values first, then similarity."""
    wanted = {k.upper(): str(v) for k, v in wanted.items()}
    target = " ".join(wanted.values())
    scored = []
    for row in table.rows:
        key = table.key_of(row)
        shared = sum(1 for k, v in wanted.items() if str(row.get(k, "")) == v)
        sim = max(
            [similarity(v, str(row.get(k, ""))) for k, v in wanted.items() if k in row] or [0.0]
        )
        sim = max(sim, similarity(target, " ".join(key.values())))
        scored.append((shared, sim, _key_text(key)))
    scored.sort(key=lambda t: (-t[0], -t[1], t[2]))
    out = []
    for shared, sim, text in scored:
        if shared == 0 and sim < 0.5:
            continue
        if text not in out:
            out.append(text)
        if len(out) == limit:
            break
    return out


def table_hint(table: Table, wanted: dict[str, str]) -> str:
    """Key fields of ``table`` and its nearest existing keys."""
    near = nearest_keys(table, wanted)
    text = f"Key fields of {table.name}: {', '.join(table.key)}."
    if near:
        text += f" Nearest existing keys: {'; '.join(near)}."
    else:
        text += " No existing key is close to the one asked for."
    return text + " (A hint, not evidence: it can't be cited.)"


def _job_run(ls: Landscape, job: str, day: str, users: dict[str, str]) -> dict[str, Any] | None:
    lines = ls.read_lines(f"logs/sm37/{job}/{day}.log")
    if not lines:
        return None
    start = lines[0].split(" ", 1)[0]
    text = " ".join(lines).lower()
    status = "cancelled" if "cancel" in text else "finished" if "finish" in text else "unknown"
    return {"job": job, "start": start, "status": status, "user": users.get(job, "?")}


def job_hint(ls: Landscape, job: str, day: str) -> str:
    """Jobs that ran on ``day``, closest name first; plus other dates of a similar job."""
    root = ls.root / "logs" / "sm37"
    users: dict[str, str] = {}
    try:
        for r in ls.load_table("TBTCP").rows:
            users.setdefault(str(r["JOBNAME"]), str(r.get("AUTHCKNAM", "?")))
    except KeyError:
        pass
    runs = []
    for d in sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else []:
        run = _job_run(ls, d.name, day, users)
        if run:
            runs.append((similarity(job, d.name), run))
    runs.sort(key=lambda t: (-t[0], t[1]["start"], t[1]["job"]))
    parts = []
    if runs:
        shown = [
            f"{r['job']} ({r['status']}, started {r['start']}, step user {r['user']})"
            for _, r in runs[:8]
        ]
        parts.append(f"Jobs with a log on {day}, closest name first: {'; '.join(shown)}.")
    else:
        parts.append(f"No job has a log on {day}.")
    similar = [
        d.name
        for d in (sorted(root.iterdir()) if root.is_dir() else [])
        if d.is_dir() and d.name != job.upper() and similarity(job, d.name) >= 0.6
    ]
    if similar:
        dates = {n: sorted(p.stem for p in (root / n).glob("*.log")) for n in similar[:3]}
        parts.append(
            "Similar job names: "
            + "; ".join(f"{n} (logs: {', '.join(ds[-4:])})" for n, ds in dates.items())
            + "."
        )
    return " ".join(parts) + " (A hint, not evidence: it can't be cited.)"


def idoc_hint(ls: Landscape, docnum: str) -> str:
    """The IDocs numerically closest to ``docnum`` (same period), with partner and status."""
    try:
        rows = ls.load_table("EDIDC").rows
    except KeyError:
        return ""
    digits = re.sub(r"\D", "", docnum)
    n = int(digits) if digits else 0
    near = sorted(rows, key=lambda r: abs(int(r["DOCNUM"]) - n))[:MAX_HINTS]
    shown = [
        f"{int(r['DOCNUM'])} ({r['MESTYP']} from {r['SNDPRN']}, status {r['STATUS']}, {r['CREDAT']})"
        for r in near
    ]
    return (
        f"Nearest IDoc numbers: {'; '.join(shown)}. (A hint, not evidence: it can't be cited.)"
        if shown
        else ""
    )


def org_hint(table: Table, given: dict[str, str]) -> str:
    """An org-level lookup that wasn't by the full key: name the missing key fields."""
    missing = [k for k in table.key if k not in given]
    return (
        f"Only a lookup by the full key of {table.name} ({', '.join(table.key)}) shows a row is "
        f"missing; also give {', '.join(missing)}. " + table_hint(table, given)
    )
