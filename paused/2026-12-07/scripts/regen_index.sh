#!/bin/bash
# Rebuild eval/reports/INDEX.md in the given checkout from its own report.py.
set -e
cd "$1/eval" && PYTHONPATH=../backend "$HOME/Documents/erp-incident-copilot/backend/.venv/bin/python" -c "
from pathlib import Path; import report; report.write_index(Path('reports'))"
