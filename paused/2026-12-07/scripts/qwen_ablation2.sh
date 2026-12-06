#!/bin/bash
# Resume of the qwen2.5:7b dev ablation after configs 4-5 crashed on an iCloud-evicted CA file.
# Same pinned worktree and flags as ablation.py; runs replay.py directly so the log streams live.
set -u
PIN="$1"
S=/private/tmp/claude-501/s/769618998506/scratchpad
export DIRECT_API=ollama DIRECT_MODEL=qwen2.5:7b OLLAMA_NUM_CTX=8192 PYTHONUNBUFFERED=1 LLM_PROVIDER=direct
export EVAL_REPORTS_DIR="$PIN/eval/reports"
P="$HOME/code/.venvs/erp/bin/python"   # outside iCloud
cd "$PIN"
NOTE="qwen2.5:7b ablation (direct Ollama, num_ctx 8192); restarted after configs 4-5 crashed on an iCloud-evicted CA file"
echo "== pinned at $(git rev-parse --short HEAD), $(date -u +%FT%TZ), python $P"

# run <name> <runs> <hints> <hybrid> <votes> <verifier> <note>; sets LAST to the scores.json path
run() {
  echo "== $1 x$2 $(date -u +%FT%TZ)"
  TOOL_HINTS=$3 HYBRID=$4 VOTES=$5 VERIFIER=$6 \
    $P eval/replay.py --split dev --provider direct --runs "$2" --note "ablation $1; $7" \
    | tee "$S/.qwen_run.out"
  echo "exit=${PIPESTATUS[0]}"
  LAST=$(sed -n 's/^Report: \(.*\)\.md$/\1.scores.json/p' "$S/.qwen_run.out" | tail -1)
  echo "report: ${LAST:-none}"
}

run voting 1 on on 3 off "$NOTE"; VOTING=$LAST
run full 1 on on 3 on "$NOTE"; FULL=$LAST

R=eval/reports
B=$R/20261206T122558Z-682bec5-direct-qwen2.5_7b.scores.json
H=$R/20261206T142056Z-682bec5-direct-qwen2.5_7b.scores.json
Y=$R/20261206T161137Z-682bec5-direct-qwen2.5_7b.scores.json
if [ -n "$VOTING" ] && [ -f "$VOTING" ] && [ -n "$FULL" ] && [ -f "$FULL" ]; then
  $P eval/ablation.py compare "$B" "$H" "$Y" "$VOTING" "$FULL"
else
  echo "== missing a report (voting='$VOTING' full='$FULL'); comparison not written"
fi

# The measured baseline was 5/60, which meets the >=5/60 bar: three more full runs.
run full 3 on on 3 on "qwen2.5:7b full config, 3 more runs; $NOTE"
rm -f "$S/.qwen_run.out"
echo "ABLATION2-DONE $(date -u +%FT%TZ)"
