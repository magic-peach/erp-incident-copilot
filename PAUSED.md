# Paused: 2026-12-07

All runs were stopped on 2026-12-06 at about 19:12 UTC, and nothing is running. This file says
what is done, what is partial, and how to pick each run up again. Every number below comes from
a report or checkpoint named next to it.

## Branches

| Branch | Commit | State |
|---|---|---|
| `main` | the commit that adds this file (parent `6cc986f`) | finished work only |
| `phase3` | `e067c8b` | merged into main |
| `phase4` | `682bec5` | merged into main (PR #1) |
| `wip/eval-runs-paused-2026-12-07` | `39aa5d6` | partial runs: reports, checkpoint backups, runner scripts (`paused/2026-12-07/`) |

The Gemini runs use detached worktrees pinned at `418285a` (`~/Documents/erp-incident-copilot-gemini-pin`)
and `602a0f7` (`~/Documents/erp-incident-copilot-gemini-pin2`). The qwen2.5:7b ablation uses
`~/code/erp-incident-copilot-qwen-pin` at `682bec5`. `replay.py --resume` refuses to continue a run
from any other commit, so keep these worktrees.

## Phase 3: model evaluation

| Step | Status |
|---|---|
| 1. qwen2.5:7b CI cassette, `eval/baseline.json`, push main and phase4, demo script, llama crash noted in INDEX | done (`1d8ec11`, `682bec5`, `c772368`, `79392f5`) |
| 2. qwen2.5:7b ablation on dev | partial: configs 1-3 done, config 4 at 34/60, config 5 and the 3 extra full runs not started |
| 3. Gemini on dev | partial: baseline done; full config v2 at 41/60; v1 at 20/60 |
| 4. `eval/reports/DEFAULTS.md` (defaults rule applied to dev results) | not started |
| 5. README results tables | not started |
| 6. Test split, run once with the chosen defaults | not started |

### Finished dev results on main

| Report | Model | Config | Passed |
|---|---|---|---|
| [20261206T122558Z](eval/reports/20261206T122558Z-682bec5-direct-qwen2.5_7b.md) | qwen2.5:7b | 1. baseline | 5/60 |
| [20261206T142056Z](eval/reports/20261206T142056Z-682bec5-direct-qwen2.5_7b.md) | qwen2.5:7b | 2. + tool hints | 4/60 |
| [20261206T161137Z](eval/reports/20261206T161137Z-682bec5-direct-qwen2.5_7b.md) | qwen2.5:7b | 3. + hybrid | 4/60 |
| [20261206T040510Z](eval/reports/20261206T040510Z-418285a-gemini-gemini-3.5-flash-lite.md) | Gemini 3.5 Flash-Lite | baseline | 30/60 |
| [20261206T121645Z](eval/reports/20261206T121645Z-682bec5-direct-qwen2.5_7b.md) | qwen2.5:7b | baseline, oracle evidence, 10 tickets | 6/10 |

The qwen2.5:7b baseline measured 5/60, which meets the plan's bar of at least 5/60 for running
the full ablation (configs 1-5, then three more full runs).

## Phase 4: features

All six features are built, tested with the mock provider, and on main behind flags that are off
by default (see `docs/PROPOSAL.md`). The config auditor was measured on the seeded dev variant
([report](eval/reports/20261206T072429Z-4a0d426-auditor-dev.md)). Not started: model runs for memory,
blast radius and the cross-system tickets, and the auditor's test-seed variant.

## Interrupted runs

| Run | Progress | Checkpoint (resumable) |
|---|---|---|
| qwen2.5:7b, config 4 (hints + hybrid + 3 votes) | 34/60 tickets scored, 3 passed, 1 provider error | `~/code/erp-incident-copilot-qwen-pin/eval/reports/.runs/20261206T180058Z-682bec5-direct-dev-hints+hybrid+votes3` |
| Gemini, full config with verifier v2 | 41/60 scored, 19 passed, 3 provider errors; stopped on the daily quota | `~/Documents/erp-incident-copilot-phase3/eval/reports/.runs/20261206T081449Z-602a0f7-gemini-dev-hints+hybrid+votes3+verifier` |
| Gemini, full config with verifier v1 | 20/60 scored, 7 passed | `~/Documents/erp-incident-copilot-phase3/eval/reports/.runs/20261206T041938Z-418285a-gemini-dev-hints+hybrid+votes3+verifier` |

Backup copies of the three checkpoints, the partial Gemini v2 report and the runner scripts are on
`wip/eval-runs-paused-2026-12-07` under `paused/2026-12-07/`. The run logs are not in git; they are
kept locally in `~/code/erp-paused-2026-12-07-logs/`.

Three more checkpoints in the qwen pin's `.runs/` (`20261206T175505Z…`, `20261206T175625Z…`,
`20261206T175627Z…`) hold only a `spec.json`. They are the attempts that crashed before any
model call. Don't resume them.

### Resume commands

Use the venv outside iCloud, `~/code/.venvs/erp`. It has the same package versions as the original
(`paused/2026-12-07/scripts/venv_freeze.txt`). `replay.py` puts its own checkout first on the import
path, so each run uses the code of the worktree it starts in.

qwen2.5:7b. Ollama must be running with `qwen2.5:7b` pulled, and nothing else should use it:

```bash
cd ~/code/erp-incident-copilot-qwen-pin
export DIRECT_API=ollama DIRECT_MODEL=qwen2.5:7b OLLAMA_NUM_CTX=8192 LLM_PROVIDER=direct \
  PYTHONUNBUFFERED=1 EVAL_REPORTS_DIR=$PWD/eval/reports
PY=~/code/.venvs/erp/bin/python
# finish config 4 (features come from the checkpoint)
$PY eval/replay.py --resume 20261206T180058Z-682bec5-direct-dev-hints+hybrid+votes3
# config 5, once
TOOL_HINTS=on HYBRID=on VOTES=3 VERIFIER=on $PY eval/replay.py --split dev --provider direct \
  --runs 1 --note "ablation full; qwen2.5:7b ablation (direct Ollama, num_ctx 8192)"
# five-config comparison: the three reports above, then the config 4 and 5 reports
$PY eval/ablation.py compare eval/reports/<config 1..5>.scores.json
# then the three extra full runs
TOOL_HINTS=on HYBRID=on VOTES=3 VERIFIER=on $PY eval/replay.py --split dev --provider direct \
  --runs 3 --note "ablation full; qwen2.5:7b full config, 3 more runs"
```

Gemini (free tier; the daily quota resets at 08:00 UTC; set `GEMINI_API_KEY` in the shell, never in a file in the repo):

```bash
export LLM_PROVIDER=gemini PYTHONUNBUFFERED=1 \
  EVAL_REPORTS_DIR=~/Documents/erp-incident-copilot-phase3/eval/reports
PY=~/code/.venvs/erp/bin/python
# v2 first: 19 tickets left
(cd ~/Documents/erp-incident-copilot-gemini-pin2 && \
  $PY eval/replay.py --resume 20261206T081449Z-602a0f7-gemini-dev-hints+hybrid+votes3+verifier)
# v1 only if quota is left; budget the calls
(cd ~/Documents/erp-incident-copilot-gemini-pin && \
  $PY eval/replay.py --resume 20261206T041938Z-418285a-gemini-dev-hints+hybrid+votes3+verifier --max-calls <N>)
```

`paused/2026-12-07/scripts/gemini_days.sh` is the loop that did this once per quota day.

## Known issues

- **iCloud eviction.** `~/Documents` syncs to iCloud with storage optimisation on. It evicted about
  4,000 files from `backend/.venv`, 900 from `.git`, and files in the worktrees. Sandboxed processes
  then failed to read them: a missing CA file crashed qwen configs 4-5 before any model call. Check
  with `find <dir> -flags +dataless`, and restore with `brctl download <file>`, one file at a time. The
  repo and its worktrees should move out of `~/Documents` (then run `git worktree repair`).
- **`eval/ablation.py run`** exits 0 even when a config's replay crashes, and prints each config's
  output only when that config finishes, so there is no live log. The resume commands above call
  `replay.py` directly instead.
- **The Gemini pins predate `2f9bfd5`.** That commit stops a malformed tool argument from crashing a
  run. Because a resume must use the run's own commit, a crash there means starting a new run on
  the fixed commit, noted in its report.
- **`~/code/.venvs/erp`'s editable install points at `~/code/erp-demo/backend`.** It doesn't affect
  runs, which import from their own checkout.
- **The 10-ticket oracle check did not predict the real baseline.** It passed 6/10 with perfect
  evidence; the real baseline is 5/60. With oracle evidence, the four failures were all wrong categories.

## Next three things

1. Move the repo and its worktrees out of `~/Documents`, then fix the two `ablation.py` issues on
   main, with tests.
2. Finish the qwen2.5:7b ablation: config 4 (26 tickets left), config 5, the comparison, then three
   more full runs.
3. Finish Gemini v2 (19 tickets), then v1 if quota is left. Then write `DEFAULTS.md` using the rule
   in the plan, add the README tables, and run the test split once.
