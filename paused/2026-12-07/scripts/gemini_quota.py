"""Print today's Gemini quota against the calls each pending run still needs.

Usage: gemini_quota.py RUN_ID... ; last line is the calls left today (for the shell).
Uses the pinned v2 worktree's replay helpers; reports live in EVAL_REPORTS_DIR.
"""
import json, os, sys
from pathlib import Path
PIN = Path.home() / "Documents/erp-incident-copilot-gemini-pin2"
sys.path[:0] = [str(PIN / "backend"), str(PIN / "eval")]
import replay  # noqa: E402
from app.config import load_settings  # noqa: E402
settings = load_settings()
day, used, left = replay.gemini_quota(settings)
print(f"Gemini quota day {day} (Pacific): {used} calls recorded, {left} of {settings.gemini_rpd} left")
need = 0
for rid in sys.argv[1:]:
    p = replay.run_dir(rid) / "spec.json"
    if not p.is_file():
        print(f"  {rid}: finished or not started")
        continue
    spec = replay.RunSpec.from_json(json.loads(p.read_text()))
    rem = len(spec.tickets) * spec.runs - len(replay.load_state(spec)[0])
    typ, worst = replay.estimate_calls(spec, settings, rem)
    need += typ
    print(f"  {rid}: {rem} ticket runs left, about {typ} calls (at most {worst})")
print(f"  pending total about {need} calls vs {left} left today"
      + (" -> continues tomorrow" if need > left else ""))
print(left)
