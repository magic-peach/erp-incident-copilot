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

    python eval/replay.py --split dev --provider gemini --max-calls 400   # free tier, budgeted
    python eval/replay.py --resume <run-id>                           # continue a stopped run

Feature flags (TOOL_HINTS, HYBRID, VOTES, VERIFIER) are read from the environment and
recorded in the report. Each ticket's result is checkpointed under
eval/reports/.runs/<run-id>/ as soon as it finishes, so a run stopped by a daily quota
(or --max-calls) can be resumed later without redoing finished tickets.

Every finished run writes a new report, eval/reports/<timestamp>-<commit>-<provider>-<model>.md,
with its scores (.scores.json) and investigations (.jsonl.gz) beside it, and rebuilds
eval/reports/INDEX.md. A stopped run writes a report marked partial. Reports are never
overwritten.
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
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cassette import CassetteMiss, CassetteProvider, RecordingProvider  # noqa: E402
from oracle_approver import remember  # noqa: E402
from report import render, write_index  # noqa: E402
from scoring import Score, provider_failure, score  # noqa: E402

from app.agent.investigator import Investigator, agent_limits  # noqa: E402
from app.agent.providers import (  # noqa: E402
    Completion,
    DailyQuotaExhausted,
    Prompt,
    Provider,
    ProviderError,
    make_provider,
)
from app.agent.tools import ToolBox  # noqa: E402
from app.config import Features, Settings, load_settings  # noqa: E402
from app.landscape import TABLE_FOLDERS, absent_evidence_id, parse_object_key  # noqa: E402
from app.main import load_tickets  # noqa: E402
from app.memory import FixMemory  # noqa: E402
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
    run_id: str = ""
    features: dict[str, Any] = field(default_factory=dict)
    max_calls: int | None = None
    model_hint: str = ""
    # One entry per process that worked on the run: start, end, tickets done, why it stopped.
    sessions: list[dict[str, Any]] = field(default_factory=list)
    status: str = "running"
    # What the run sent as Ollama's context size (num_ctx), in words, for the report header.
    num_ctx: str = ""

    def to_json(self) -> dict[str, Any]:
        return {**self.__dict__, "started": self.started.isoformat()}

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> RunSpec:
        return cls(**{**raw, "started": datetime.fromisoformat(raw["started"])})


def split_paths(split: str) -> tuple[Path, Path]:
    """(data dir, labels file) for a split."""
    if split == "legacy":
        return REPO / "data", REPO / "data" / "ground_truth.json"
    if split.startswith(("cross_", "risk_")):
        return REPO / "data" / "gen-phase4", REPO / "data" / "gen-phase4" / "ground_truth.json"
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


class BudgetExhausted(ProviderError):
    """--max-calls reached: stop cleanly, like a daily quota."""


class CountingProvider(Provider):
    """Counts model calls and enforces --max-calls before each one."""

    def __init__(
        self, inner: Provider, limit: int | None, used: int = 0, quota_left: int | None = None
    ) -> None:
        self.inner = inner
        self.name = inner.name
        self.limit = limit
        self.used = used
        # Gemini: calls left in today's quota, from the calls earlier sessions recorded.
        self.quota_left = quota_left

    async def __aenter__(self) -> CountingProvider:
        await self.inner.__aenter__()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.inner.__aexit__(*exc)

    async def complete(self, prompt: Prompt) -> Completion:
        if self.limit is not None and self.used >= self.limit:
            raise BudgetExhausted(f"--max-calls {self.limit} reached")
        if self.quota_left is not None and self.used >= self.quota_left:
            raise DailyQuotaExhausted(
                "today's Gemini quota is used up (calls recorded by earlier sessions today)"
            )
        self.used += 1
        return await self.inner.complete(prompt)


def _set_seed(provider: Any, seed: int) -> None:
    """Point the innermost provider at this run's seed (DirectProvider reads ``_seed``)."""
    while provider is not None:
        if hasattr(provider, "_seed"):
            provider._seed = seed
        provider = getattr(provider, "inner", None)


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


def estimate_calls(
    spec: RunSpec, settings: Settings, remaining: int | None = None
) -> tuple[int, int]:
    """(typical, worst case) model calls for ``remaining`` ticket runs (default: the whole
    run), counting votes and verifier calls. A rough guide, not a measurement."""
    f = Features(**spec.features)
    plan_typical, plan_max = (0, 0) if spec.oracle else (3, 4 * 2)
    verify_typical, verify_max = (1, 2) if f.verifier else (0, 0)
    typical = plan_typical + f.votes + 1 + verify_typical
    worst = plan_max + f.votes * settings.diagnose_attempts + settings.fix_attempts + verify_max
    n = len(spec.tickets) * spec.runs if remaining is None else remaining
    return n * typical, n * worst


QUOTA_TZ = ZoneInfo("America/Los_Angeles")  # Gemini's daily quotas reset at midnight Pacific


def quota_day(when: datetime) -> str:
    return when.astimezone(QUOTA_TZ).date().isoformat()


def gemini_calls_on(day: str) -> int:
    """Gemini calls recorded by replay sessions that started on ``day`` (Pacific).

    Read from every run's checkpoint and every report, once per run. It only knows calls
    made through this tool; the server's 429 still decides in the end.
    """
    specs: dict[str, dict[str, Any]] = {}
    for path in sorted(REPORTS.glob("*.scores.json")):
        meta = json.loads(path.read_text()).get("meta", {})
        if meta.get("provider") == "gemini":
            specs[meta.get("run_id") or path.name] = meta
    for path in sorted((REPORTS / ".runs").glob("*/spec.json")):
        raw = json.loads(path.read_text())
        if raw.get("provider") == "gemini":
            specs[raw.get("run_id") or str(path)] = raw
    total = 0
    for raw in specs.values():
        for sess in raw.get("sessions") or []:
            start = sess.get("start")
            if start and quota_day(datetime.fromisoformat(start)) == day:
                total += int(sess.get("calls") or 0)
    return total


def gemini_quota(settings: Settings) -> tuple[str, int, int]:
    """(today's quota day, calls recorded on it, calls left of GEMINI_RPD)."""
    day = quota_day(datetime.now(UTC))
    used = gemini_calls_on(day)
    return day, used, max(settings.gemini_rpd - used, 0)


def num_ctx_text(provider: str, settings: Settings) -> str:
    """What this run sends as Ollama's context size, for the report header."""
    if provider == "router":
        return (
            "not sent: the router doesn't forward it, so an Ollama backend uses its default "
            "(see docs/ROUTER_FOLLOWUPS.md)"
        )
    if provider == "direct" and settings.direct_api == "ollama":
        if settings.ollama_num_ctx:
            return f"{settings.ollama_num_ctx} (sent with every call)"
        return "not sent (Ollama's default)"
    return "n/a (not an Ollama run)"


def machine_state() -> dict[str, Any]:
    """Load average and the models Ollama has loaded (best effort), for the report header."""
    state: dict[str, Any] = {"load": [round(x, 2) for x in os.getloadavg()]}
    try:
        import httpx

        ps = httpx.get("http://localhost:11434/api/ps", timeout=10).json()
        state["ollama_models"] = [m["name"] for m in ps.get("models", [])]
        # The context size each model was actually loaded with.
        state["ollama_context"] = {
            m["name"]: m["context_length"] for m in ps.get("models", []) if "context_length" in m
        }
    except Exception:  # Ollama may simply not be running
        state["ollama_models"] = None
    return state


def run_dir(run_id: str) -> Path:
    return REPORTS / ".runs" / run_id


def save_spec(spec: RunSpec) -> None:
    d = run_dir(spec.run_id)
    d.mkdir(parents=True, exist_ok=True)
    (d / "spec.json").write_text(json.dumps(spec.to_json(), indent=1) + "\n")


def load_state(spec: RunSpec) -> tuple[list[Score], list[Investigation]]:
    """Scores and investigations checkpointed so far."""
    d = run_dir(spec.run_id)
    scores, invs = [], []
    if (d / "scores.jsonl").is_file():
        scores = [
            Score(**json.loads(line)) for line in (d / "scores.jsonl").read_text().splitlines()
        ]
    if (d / "dump.jsonl").is_file():
        for line in (d / "dump.jsonl").read_text().splitlines():
            raw = json.loads(line)
            if "provider_error" not in raw:
                raw.pop("run", None)
                raw.pop("oracle_decision", None)
                invs.append(Investigation.model_validate(raw))
    return scores, invs


async def replay(args: argparse.Namespace, spec: RunSpec) -> str:
    """Run every (run, ticket) not yet checkpointed. Returns "done" or why it stopped."""
    data_dir, labels = split_paths(spec.split)
    truth = json.loads(labels.read_text())["tickets"]
    base = replace(
        load_settings(),
        data_dir=data_dir,
        llm_provider=spec.provider,
        features=Features(**spec.features),
    )
    tickets = load_tickets(base.tickets_dir)
    tools = ToolBox(base.landscape_source, hints=base.features.tool_hints)
    prices = load_prices()
    done_scores, _ = load_state(spec)
    done = {(s.run, s.ticket_id) for s in done_scores}
    d = run_dir(spec.run_id)
    use_memory = bool(spec.features.get("memory"))
    passed_by = {(s.run, s.ticket_id): s.passed for s in done_scores}
    dumped = _dumped(d)
    # --max-calls is a budget per session (a free tier's limit is per day), not per run.
    quota_left = gemini_quota(base)[2] if spec.provider == "gemini" else None
    provider = CountingProvider(
        build_provider(args, replace(base, seed=spec.seed), spec),
        spec.max_calls,
        quota_left=quota_left,
    )
    session: dict[str, Any] = {
        "start": datetime.now(UTC).isoformat(timespec="seconds"),
        "machine": machine_state(),
        "tickets": 0,
    }
    spec.sessions.append(session)
    status = "done"
    try:
        async with provider:
            for run in range(1, spec.runs + 1):
                settings = replace(base, seed=spec.seed + run - 1)
                _set_seed(provider, settings.seed or 0)
                # MEMORY: a fresh memory per run, rebuilt from this run's checkpoint on resume.
                memory = FixMemory() if use_memory else None
                for tid in spec.tickets:
                    if (run, tid) in done:
                        if memory is not None and (run, tid) in dumped:
                            remember(
                                memory, tickets[tid], dumped[(run, tid)], passed_by[(run, tid)]
                            )
                        continue
                    ticket, gt = tickets[tid], truth[tid]
                    agent = Investigator(
                        tools, provider, limits=agent_limits(settings), memory=memory
                    )
                    start = time.perf_counter()
                    try:
                        if spec.oracle:
                            results = oracle_results(ticket, gt, tools, spec.decoys, spec.seed)
                            inv = await agent.diagnose_from(ticket, results)
                        else:
                            inv = await agent.investigate(ticket)
                    except CassetteMiss:
                        raise
                    except (DailyQuotaExhausted, BudgetExhausted) as exc:
                        # Stop cleanly: this ticket isn't recorded and is redone on resume.
                        # Its calls still count in the session total (they used quota).
                        status = str(exc)
                        raise _Stop from exc
                    except ProviderError as exc:
                        s = provider_failure(tid, gt, run, str(exc))
                        dump_line = {
                            "run": run,
                            "ticket_id": tid,
                            "provider_error": str(exc),
                        }
                    else:
                        s = score(inv, gt, tools, run, time.perf_counter() - start, prices)
                        dump_line = {"run": run, **inv.model_dump()}
                        if memory is not None:
                            dump_line["oracle_decision"] = remember(memory, ticket, inv, s.passed)
                    with (d / "dump.jsonl").open("a") as f:
                        f.write(json.dumps(dump_line) + "\n")
                    with (d / "scores.jsonl").open("a") as f:
                        f.write(json.dumps(s.to_json()) + "\n")
                    session["tickets"] += 1
                    mark = "PASS" if s.passed else "FAIL"
                    print(f"run {run} {tid} {mark} {s.reason}", flush=True)
    except _Stop:
        pass
    finally:
        session["end"] = datetime.now(UTC).isoformat(timespec="seconds")
        session["stopped"] = None if status == "done" else status
        session["calls"] = provider.used
        session["machine_end"] = machine_state()
        save_spec(spec)
    return status


def _dumped(d: Path) -> dict[tuple[int, str], Investigation]:
    """This run's checkpointed investigations by (run, ticket), for rebuilding memory."""
    out: dict[tuple[int, str], Investigation] = {}
    if (d / "dump.jsonl").is_file():
        for line in (d / "dump.jsonl").read_text().splitlines():
            raw = json.loads(line)
            if "provider_error" in raw:
                continue
            run = raw.pop("run")
            raw.pop("oracle_decision", None)
            out[(run, raw["ticket_id"])] = Investigation.model_validate(raw)
    return out


class _Stop(Exception):
    """Internal: unwind the run loop after a clean stop."""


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
    parser.add_argument(
        "--split",
        default="dev",
        choices=["dev", "test", "legacy", "cross_dev", "cross_test", "risk_dev"],
    )
    parser.add_argument(
        "--provider", default="mock", choices=["mock", "router", "direct", "gemini"]
    )
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--seed", type=int, default=0, help="run r uses seed+r-1 (LLM_SEED)")
    parser.add_argument("--tickets", nargs="*", help="only these ticket IDs of the split")
    parser.add_argument(
        "--oracle-evidence", action="store_true", help="skip investigation (eval only)"
    )
    parser.add_argument(
        "--decoys",
        type=int,
        default=DEFAULT_DECOYS,
        help="decoy records with --oracle-evidence",
    )
    parser.add_argument("--record", type=Path, help="record replies to this cassette")
    parser.add_argument(
        "--cassette", type=Path, help="replay this cassette instead of calling a model"
    )
    parser.add_argument(
        "--check", type=Path, help="with --cassette: fail if worse than this baseline"
    )
    parser.add_argument(
        "--max-calls",
        type=int,
        help="hard budget of model calls for this session (resume to continue)",
    )
    parser.add_argument("--resume", metavar="RUN_ID", help="continue a stopped run")
    parser.add_argument("--note", default="", help="free text recorded in the report and index")
    parser.add_argument("--no-report", action="store_true", help="print only (CI); writes nothing")
    args = parser.parse_args()
    if args.record and args.cassette:
        parser.error("--record and --cassette are exclusive")

    commit = git_commit()
    if args.resume:
        spec_path = run_dir(args.resume) / "spec.json"
        if not spec_path.is_file():
            parser.error(f"no stopped run {args.resume!r} under {REPORTS / '.runs'}")
        spec = RunSpec.from_json(json.loads(spec_path.read_text()))
        if spec.commit != commit:
            parser.error(
                f"run {spec.run_id} was started at commit {spec.commit}, but the code is now "
                f"{commit}; resume it from that commit so every ticket is scored by the same code"
            )
        if args.max_calls is not None:
            spec.max_calls = args.max_calls
    else:
        ids = split_ids(args.split)
        if args.tickets:
            unknown = sorted(set(args.tickets) - set(ids))
            if unknown:
                parser.error(f"not in the {args.split} split: {', '.join(unknown)}")
            ids = [t for t in ids if t in set(args.tickets)]
        settings = load_settings()
        features = settings.features
        if features.memory and args.split not in ("dev", "cross_dev", "risk_dev"):
            parser.error("MEMORY=on is evaluated on the dev split only (its approver reads labels)")
        provider = "cassette" if args.cassette else args.provider
        started = datetime.now(UTC)
        model_hint = {
            "gemini": settings.direct_model or settings.gemini_model,
            "direct": settings.direct_model or settings.direct_api,
        }.get(provider, "")
        spec = RunSpec(
            split=args.split,
            provider=provider,
            runs=args.runs,
            seed=args.seed,
            oracle=args.oracle_evidence,
            decoys=args.decoys if args.oracle_evidence else 0,
            tickets=ids,
            commit=commit,
            started=started,
            cassette=_shown_path(args.cassette) if args.cassette else None,
            note=args.note,
            features=features.__dict__.copy(),
            max_calls=args.max_calls,
            model_hint=model_hint,
            num_ctx="n/a (cassette)" if args.cassette else num_ctx_text(provider, settings),
        )
        label = features.label() + ("-oracle" if spec.oracle else "")
        spec.run_id = unique_run_id(
            f"{started.strftime('%Y%m%dT%H%M%SZ')}-{commit}-{provider}-{args.split}-{label}"
        )
        save_spec(spec)

    settings = load_settings()
    left_runs = len(spec.tickets) * spec.runs - len(load_state(spec)[0])
    typical, worst = estimate_calls(spec, settings, left_runs)
    print(
        f"run {spec.run_id}: {left_runs} of {len(spec.tickets) * spec.runs} ticket runs left, "
        f"features {Features(**spec.features).label()}; about {typical} model calls "
        f"(at most {worst})" + (f", hard limit {spec.max_calls}" if spec.max_calls else ""),
        flush=True,
    )
    if spec.provider == "gemini" and not args.cassette:
        day, used, left = gemini_quota(settings)
        print(
            f"Gemini quota day {day} (resets at midnight Pacific): {used} calls recorded so "
            f"far, {left} left of GEMINI_RPD={settings.gemini_rpd}. This session estimates "
            f"about {typical} calls"
            + (
                "; it will checkpoint and stop when the quota runs out."
                if typical > min(left, spec.max_calls or left)
                else "."
            ),
            flush=True,
        )
    try:
        status = asyncio.run(replay(args, spec))
    except BaseException:
        if args.no_report:
            _remove_run(spec)
        raise
    scores, invs = load_state(spec)
    passed = sum(s.passed for s in scores)
    total = len(spec.tickets) * spec.runs
    print(f"\n{passed}/{len(scores)} passed ({len(scores)} of {total} ticket runs done).")

    finished = status == "done"
    spec.status = "done" if finished else "partial"
    save_spec(spec)
    if args.no_report:
        _remove_run(spec)
    else:
        write_outputs(spec, scores, invs, partial=not finished)
        if finished:
            _remove_run(spec)
        else:
            print(f"Stopped ({status}). Resume with: python eval/replay.py --resume {spec.run_id}")

    if args.check:
        problems = check_baseline(scores, spec, args.check)
        if problems:
            raise SystemExit("worse than the baseline: " + "; ".join(problems))
    if not finished:
        raise SystemExit(3)


def _shown_path(path: Path) -> str:
    """A path relative to the repo when it is inside it, else absolute."""
    full = path.resolve()
    return str(full.relative_to(REPO)) if full.is_relative_to(REPO) else str(full)


def unique_run_id(run_id: str) -> str:
    n, candidate = 1, run_id
    while run_dir(candidate).exists():
        n += 1
        candidate = f"{run_id}-{n}"
    return candidate


def _remove_run(spec: RunSpec) -> None:
    d = run_dir(spec.run_id)
    for f in d.glob("*"):
        f.unlink()
    if d.is_dir():
        d.rmdir()


def write_outputs(
    spec: RunSpec, scores: list[Score], invs: list[Investigation], *, partial: bool
) -> None:
    """A new report (never overwriting one), its scores and investigations, and the index."""
    model = model_name(invs, spec.model_hint or spec.provider)
    stem = f"{spec.started.strftime('%Y%m%dT%H%M%SZ')}-{spec.commit}-{spec.provider}-{model}"
    stem = unique_stem(stem + ("-partial" if partial else ""))
    truth = json.loads(split_paths(spec.split)[1].read_text())["tickets"]
    (REPORTS / f"{stem}.md").write_text(render(scores, invs, spec, model, truth))
    meta = {**spec.to_json(), "model": model}
    (REPORTS / f"{stem}.scores.json").write_text(
        json.dumps({"meta": meta, "scores": [s.to_json() for s in scores]}, indent=1) + "\n"
    )
    src = run_dir(spec.run_id) / "dump.jsonl"
    with gzip.open(REPORTS / f"{stem}.jsonl.gz", "wt") as out:
        out.write(src.read_text() if src.is_file() else "")
    write_index(REPORTS)
    print(f"Report: {REPORTS / (stem + '.md')}")


if __name__ == "__main__":
    main()
