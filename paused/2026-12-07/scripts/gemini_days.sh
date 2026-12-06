#!/bin/bash
# Gemini free tier, dev split, one session per quota day (resets 08:00 UTC), at most 7 days.
# Priority: 1) baseline resume (pin @418285a) 2) full v2 (pin2 @602a0f7) 3) full v1 resume (pin).
set -u
S=/private/tmp/claude-501/s/769618998506/scratchpad
set -a; . $S/.gemini.env; set +a
export PYTHONUNBUFFERED=1 LLM_PROVIDER=gemini
export EVAL_REPORTS_DIR="$HOME/Documents/erp-incident-copilot-phase3/eval/reports"
P="$HOME/Documents/erp-incident-copilot/backend/.venv/bin/python"
PIN1="$HOME/Documents/erp-incident-copilot-gemini-pin"
PIN2="$HOME/Documents/erp-incident-copilot-gemini-pin2"
BASE=20261206T040510Z-418285a-gemini-dev-baseline
V1=20261206T041938Z-418285a-gemini-dev-hints+hybrid+votes3+verifier
RUNS="$EVAL_REPORTS_DIR/.runs"
pending() { [ -f "$RUNS/$1/spec.json" ]; }
left_today() { $P $S/gemini_quota.py "$@" | tee /dev/stderr | tail -1; }
for day in 1 2 3 4 5 6 7; do
  now=$(date -u +%s); next=$(date -u -j -f %F-%H:%M "$(date -u +%F)-08:02" +%s)
  if [ "$day" -gt 1 ] || [ "$now" -lt "$next" ]; then
    [ "$now" -ge "$next" ] && next=$((next + 86400))
    echo "== waiting for the quota reset until $(date -u -r $next +%FT%TZ)"; sleep $((next - now))
  fi
  V2=$(cat $S/full_v2.runid 2>/dev/null || true)
  echo "== day $day $(date -u +%FT%TZ)"
  left=$(left_today $BASE ${V2:-} $V1)
  if pending $BASE && [ "$left" -gt 10 ]; then
    echo "== baseline resume (budget $((left - 5)))"
    (cd "$PIN1" && $P eval/replay.py --resume $BASE --max-calls $((left - 5))); echo "exit=$?"
    left=$(left_today 2>/dev/null)
  fi
  if [ "$left" -gt 10 ]; then
    if [ -z "${V2:-}" ]; then
      echo "== full v2 start"
      (cd "$PIN2" && TOOL_HINTS=on HYBRID=on VOTES=3 VERIFIER=on $P eval/replay.py --split dev \
        --provider gemini --note "ablation full (verifier v2); Gemini free tier, resumed over several days") \
        | tee $S/full_v2.start.out; echo "exit=${PIPESTATUS[0]}"
      sed -n 's/^run \([^:]*\):.*/\1/p' $S/full_v2.start.out | head -1 > $S/full_v2.runid
    elif pending "$V2"; then
      echo "== full v2 resume"; (cd "$PIN2" && $P eval/replay.py --resume "$V2"); echo "exit=$?"
    fi
    left=$(left_today 2>/dev/null)
  fi
  V2=$(cat $S/full_v2.runid 2>/dev/null || true)
  if [ -n "$V2" ] && ! pending "$V2" && pending $V1 && [ "$left" -gt 10 ]; then
    echo "== full v1 resume (budget $((left - 5)))"
    (cd "$PIN1" && $P eval/replay.py --resume $V1 --max-calls $((left - 5))); echo "exit=$?"
  fi
  if ! pending $BASE && [ -n "$V2" ] && ! pending "$V2" && ! pending $V1; then break; fi
done
echo GEMINI-DAYS-DONE
