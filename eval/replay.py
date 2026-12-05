"""Replay a ticket split through the agent and score it against the labels.

eval/ is the only code that reads the label files (data/ground_truth.json and
data/gen/ground_truth.json). The agent runs on the pristine landscape of its
split, read-only, so a replay never changes anything.

    python eval/replay.py --split dev --runs 3                       # mock provider
    python eval/replay.py --split dev --runs 3 --provider router
    python eval/replay.py --split test --provider direct              # held-out, once
    python eval/replay.py --split dev --oracle-evidence               # skip investigation
    python eval/replay.py --split legacy --provider router --record backend/tests/cassettes/x.json.gz
    python eval/replay.py --split legacy --cassette backend/tests/cassettes/x.json.gz --check eval/baseline.json

Every run writes a new report, eval/reports/<timestamp>-<commit>-<provider>-<model>.md,
with its scores (.scores.json) and investigations (.jsonl.gz) beside it, and
rebuilds eval/reports/INDEX.md. Reports are never overwritten.
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import os
import random
import re
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cassette import CassetteMiss, CassetteProvider, RecordingProvider  # noqa: E402
from report import render, write_index  # noqa: E402
from scoring import Score, provider_failure, score  # noqa: E402

from app.agent.investigator import Investigator, agent_limits  # noqa: E402
from app.agent.providers import Provider, ProviderError, make_provider  # noqa: E402
from app.agent.tools import ToolBox  # noqa: E402
from app.config import Settings, load_settings  # noqa: E402
from app.landscape import TABLE_FOLDERS, absent_evidence_id, parse_object_key  # noqa: E402
from app.main import load_tickets  # noqa: E402
from app.models import EvidenceRecord, Investigation, Ticket, ToolResult  # noqa: E402
from app.pricing import load_prices  # noqa: E402

REPORTS = Path(os.environ.get("EVAL_REPORTS_DIR", REPO / "eval" / "reports"))
SPLITS = REPO / "data" / "splits.json"
DEFAULT_DECOYS = 12


@dataclass
class RunSpec:
    """Everything that identifies a replay, recorded in its report."""

    split: str
    provider: str
    runs: int
    seed: int
    oracle: bool
    decoys: int
    tickets: list[str]
    commit: str
    started: datetime
    cassette: str | None = None
    note: str = ""


def split_paths(split: str) -> tuple[Path, Path]:
    """(data dir, labels file) for a split."""
    if split == "legacy":
        return REPO / "data", REPO / "data" / "ground_truth.json"
    return REPO / "data" / "gen", REPO / "data" / "gen" / "ground_truth.json"


def split_ids(split: str) -> list[str]:
    return list(json.loads(SPLITS.read_text())[split])


def git_commit() -> str:
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=REPO,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        dirty = subprocess.run(
            [
                "git",
                "status",
                "--porcelain",
                "--",
                "backend/app",
                "eval",
                "data",
                "config",
                ":!eval/reports",
            ],
            cwd=REPO,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return f"{sha}-dirty" if dirty else sha


# --------------------------------------------------------------------------- oracle evidence


def oracle_results(
    ticket: Ticket, gt: dict[str, Any], tools: ToolBox, decoys: int, seed: int
) -> list[ToolResult]:
    """The labelled records plus ``decoys`` unrelated table rows (deterministic per ticket).

    Eval-only: it hands the model the right evidence so the diagnosis and fix stages
    can be measured on their own.
    """
    records: list[EvidenceRecord] = []
    wanted = list(gt.get("key_evidence") or [])
    if gt["root_cause_object"]:
        table, key = parse_object_key(gt["root_cause_object"])
        prefix = tools.ls.load_table(table).prefix
        wanted.insert(0, f"{prefix}:{gt['root_cause_object']}")
        wanted.insert(1, absent_evidence_id(prefix, table, key))
    for ev in dict.fromkeys(wanted):
        rec = tools.resolve(ev)
        if rec is not None:
            records.append(rec)

    rng = random.Random(f"{seed}:{ticket.id}")
    pool: list[str] = []
    for folder in sorted(TABLE_FOLDERS):
        for name in tools.ls.tables_in(folder):
            t = tools.ls.load_table(name)
            pool += [
                f"{t.prefix}:{name}/" + ",".join(f"{k}={v}" for k, v in sorted(t.key_of(r).items()))
                for r in t.rows
            ]
    have = {r.id for r in records}
    pool = [p for p in pool if p not in have]
    for ev in rng.sample(pool, min(decoys, len(pool))):
        rec = tools.resolve(ev)
        if rec is not None:
            records.append(rec)
    rng.shuffle(records)
    return [ToolResult(tool="oracle_evidence", args={"decoys": decoys}, records=records)]


# --------------------------------------------------------------------------- run


def build_provider(args: argparse.Namespace, settings: Settings, spec: RunSpec) -> Provider:
    if args.cassette:
        return CassetteProvider(args.cassette)
    inner = make_provider(settings)
    if args.record:
        meta = {
            "split": spec.split,
            "provider": spec.provider,
            "seed": spec.seed,
            "commit": spec.commit,
        }
        return RecordingProvider(inner, args.record, meta)
    return inner


async def replay(
    args: argparse.Namespace, spec: RunSpec, dump: Path
) -> tuple[list[Score], list[Investigation]]:
    data_dir, labels = split_paths(spec.split)
    truth = json.loads(labels.read_text())["tickets"]
    base = replace(load_settings(), data_dir=data_dir, llm_provider=spec.provider)
    tickets = load_tickets(base.tickets_dir)
    tools = ToolBox(base.landscape_source, hints=base.features.tool_hints)
    prices = load_prices()
    scores: list[Score] = []
    invs: list[Investigation] = []
    provider = build_provider(args, replace(base, seed=spec.seed), spec)
    with gzip.open(dump, "wt") as out:
        async with provider:
            for run in range(1, spec.runs + 1):
                settings = replace(base, seed=spec.seed + run - 1)
                if hasattr(provider, "_seed"):
                    provider._seed = settings.seed
                for tid in spec.tickets:
                    ticket, gt = tickets[tid], truth[tid]
                    inv_agent = Investigator(tools, provider, limits=agent_limits(settings))
                    start = time.perf_counter()
                    try:
                        if spec.oracle:
                            results = oracle_results(ticket, gt, tools, spec.decoys, spec.seed)
                            inv = await inv_agent.diagnose_from(ticket, results)
                        else:
                            inv = await inv_agent.investigate(ticket)
                    except CassetteMiss:
                        raise
                    except ProviderError as exc:
                        s = provider_failure(tid, gt, run, str(exc))
                        scores.append(s)
                        out.write(
                            json.dumps({"run": run, "ticket_id": tid, "provider_error": str(exc)})
                            + "\n"
                        )
                        print(f"run {run} {tid} FAIL {s.reason}", flush=True)
                        continue
                    s = score(inv, gt, tools, run, time.perf_counter() - start, prices)
                    scores.append(s)
                    invs.append(inv)
                    out.write(json.dumps({"run": run, **inv.model_dump()}) + "\n")
                    print(
                        f"run {run} {tid} {'PASS' if s.passed else 'FAIL'} {s.reason}", flush=True
                    )
    return scores, invs


def model_name(invs: list[Investigation], provider: str) -> str:
    models = Counter(c.model for inv in invs for c in inv.llm_calls if c.model)
    name = models.most_common(1)[0][0] if models else provider
    return re.sub(r"[^A-Za-z0-9.\-]+", "_", name).strip("_") or "unknown"


def unique_stem(stem: str) -> str:
    n, candidate = 1, stem
    while any(REPORTS.glob(f"{candidate}.*")):
        n += 1
        candidate = f"{stem}-{n}"
    return candidate


def check_baseline(scores: list[Score], spec: RunSpec, path: Path) -> list[str]:
    """Compare a cassette replay with the committed baseline; problems if it got worse."""
    base = json.loads(path.read_text())
    key = f"{spec.split}:{Path(spec.cassette or '').name}"
    want = base.get(key)
    if want is None:
        return [f"no baseline entry {key!r} in {path}"]
    got = {
        "passed": sum(s.passed for s in scores),
        "object": sum(bool(s.object_ok) for s in scores),
        "provider_errors": sum(s.provider_error is not None for s in scores),
    }
    problems = []
    if got["passed"] < want["passed"]:
        problems.append(f"passed {got['passed']} < baseline {want['passed']}")
    if got["object"] < want["object"]:
        problems.append(f"objects right {got['object']} < baseline {want['object']}")
    print(f"baseline {key}: got {got}, baseline {want}")
    return problems


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--split", default="dev", choices=["dev", "test", "legacy"])
    parser.add_argument("--provider", default="mock", choices=["mock", "router", "direct"])
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--seed", type=int, default=0, help="run r uses seed+r-1 (LLM_SEED)")
    parser.add_argument("--tickets", nargs="*", help="only these ticket IDs of the split")
    parser.add_argument(
        "--oracle-evidence", action="store_true", help="skip investigation (eval only)"
    )
    parser.add_argument(
        "--decoys", type=int, default=DEFAULT_DECOYS, help="decoy records with --oracle-evidence"
    )
    parser.add_argument("--record", type=Path, help="record replies to this cassette")
    parser.add_argument(
        "--cassette", type=Path, help="replay this cassette instead of calling a model"
    )
    parser.add_argument(
        "--check", type=Path, help="with --cassette: fail if worse than this baseline"
    )
    parser.add_argument("--note", default="", help="free text recorded in the report and index")
    parser.add_argument("--no-report", action="store_true", help="print only (CI); writes nothing")
    args = parser.parse_args()
    if args.record and args.cassette:
        parser.error("--record and --cassette are exclusive")

    ids = split_ids(args.split)
    if args.tickets:
        unknown = sorted(set(args.tickets) - set(ids))
        if unknown:
            parser.error(f"not in the {args.split} split: {', '.join(unknown)}")
        ids = [t for t in ids if t in set(args.tickets)]
    spec = RunSpec(
        split=args.split,
        provider="cassette" if args.cassette else args.provider,
        runs=args.runs,
        seed=args.seed,
        oracle=args.oracle_evidence,
        decoys=args.decoys if args.oracle_evidence else 0,
        tickets=ids,
        commit=git_commit(),
        started=datetime.now(UTC),
        cassette=str(args.cassette.relative_to(REPO)) if args.cassette else None,
        note=args.note,
    )
    REPORTS.mkdir(parents=True, exist_ok=True)
    tmp_dump = REPORTS / f".running-{spec.started.strftime('%Y%m%dT%H%M%S')}.jsonl.gz"
    try:
        scores, invs = asyncio.run(replay(args, spec, tmp_dump))
    except BaseException:
        tmp_dump.unlink(missing_ok=True)
        raise
    passed = sum(s.passed for s in scores)
    print(f"\n{passed}/{len(scores)} passed.")

    if args.no_report:
        tmp_dump.unlink(missing_ok=True)
    else:
        provider = spec.provider if not args.cassette else "cassette"
        model = model_name(invs, provider)
        stem = unique_stem(
            f"{spec.started.strftime('%Y%m%dT%H%M%SZ')}-{spec.commit}-{provider}-{model}"
        )
        truth = json.loads(split_paths(spec.split)[1].read_text())["tickets"]
        (REPORTS / f"{stem}.md").write_text(render(scores, invs, spec, model, truth))
        meta = {**spec.__dict__, "started": spec.started.isoformat(), "model": model}
        (REPORTS / f"{stem}.scores.json").write_text(
            json.dumps({"meta": meta, "scores": [s.to_json() for s in scores]}, indent=1) + "\n"
        )
        tmp_dump.rename(REPORTS / f"{stem}.jsonl.gz")
        write_index(REPORTS)
        print(f"Report: {REPORTS / (stem + '.md')}")

    if args.check:
        problems = check_baseline(scores, spec, args.check)
        if problems:
            raise SystemExit("worse than the baseline: " + "; ".join(problems))


if __name__ == "__main__":
    main()
