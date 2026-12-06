# Paused work, 2026-12-07

Unfinished evaluation work, saved when all runs were stopped. See `PAUSED.md` on main for the
status of each run and the commands to resume it. Nothing here is a final result.

| Folder | What it holds |
|---|---|
| `reports/` | The Gemini full-config (verifier v2) report written when the daily quota ran out (41 of 60 dev tickets), and two qwen2.5:7b ablation comparisons written after configs 4-5 crashed. Both comparisons are missing configs 4 and 5, so they are not results. |
| `runs/phase3/` | Backup copies of the resume checkpoints in `erp-incident-copilot-phase3/eval/reports/.runs/` (Gemini full config v1, 20 of 60 tickets; v2, 41 of 60). |
| `runs/qwen-pin/` | Backup copy of the qwen2.5:7b voting checkpoint in `erp-incident-copilot-qwen-pin/eval/reports/.runs/` (34 of 60 tickets). |
| `scripts/` | The runner scripts used for these runs. They read API keys from a key file outside the repo, and their paths point at the session's scratch folder: adjust them before reuse. `venv_freeze.txt` is the exact package set of the venv the runs used; `oracle10.ids` lists the 10 dev tickets of the oracle check. |
| (not in git) | The run logs are kept locally in `~/code/erp-paused-2026-12-07-logs/`. Logs are never committed. |

To resume a run, its checkpoint has to be in `eval/reports/.runs/` of the checkout that
`EVAL_REPORTS_DIR` points to. The originals are still there; copy these back only if they are lost.
