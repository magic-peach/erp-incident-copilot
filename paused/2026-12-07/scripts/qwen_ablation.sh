#!/bin/bash
# qwen2.5:7b ablation on dev from a pinned worktree: configs 1-5 once; then the full config
# 3 more times, but only if the measured baseline passes at least 5/60 (the agreed floor rule).
set -u
PIN="$1"
export DIRECT_API=ollama DIRECT_MODEL=qwen2.5:7b OLLAMA_NUM_CTX=8192 PYTHONUNBUFFERED=1 LLM_PROVIDER=direct
export EVAL_REPORTS_DIR="$PIN/eval/reports"
P="$HOME/Documents/erp-incident-copilot/backend/.venv/bin/python"
cd "$PIN"
echo "== pinned at $(git rev-parse --short HEAD), $(date -u +%FT%TZ)"
before=$(ls eval/reports/ablation-*.md 2>/dev/null | wc -l)
$P eval/ablation.py run --provider direct --split dev \
  --note "qwen2.5:7b ablation (direct Ollama, num_ctx 8192)"; echo "exit=$?"
new=$(ls -t eval/reports/ablation-*.md | head -1)
base=$($P - "$new" <<'PY'
import re, sys
row = next(l for l in open(sys.argv[1]) if l.startswith("| Tickets passed"))
m = re.search(r"\((\d+)/(\d+)\)", row.split("|")[2])
print(m.group(1) if m else -1)
PY
)
echo "== baseline passed: $base/60 (comparison: $new; ablation files before: $before)"
if [ "$base" -ge 5 ]; then
  echo "== full x3 $(date -u +%FT%TZ)"
  $P eval/ablation.py run --provider direct --split dev --configs full --runs 3 \
    --note "qwen2.5:7b full config, 3 more runs (direct Ollama, num_ctx 8192)"; echo "exit=$?"
else
  echo "== baseline below 5/60: qwen2.5:7b is at the floor; skipping the 3 extra full runs"
fi
echo "ABLATION-DONE $(date -u +%FT%TZ)"
