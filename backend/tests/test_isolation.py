"""Guards on what the agent is allowed to see.

The agent must never read the answer key, and nothing tuned into the prompts may
come from the held-out test split.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
APP = BACKEND / "app"
SPLITS = REPO / "data" / "splits.json"


def test_no_app_module_references_the_labels() -> None:
    offenders = [
        str(p.relative_to(BACKEND))
        for p in sorted(APP.rglob("*.py"))
        if re.search(r"ground_truth|key_evidence|expected_change_set", p.read_text())
    ]
    assert offenders == [], f"modules under backend/app reference the labels: {offenders}"


def test_no_test_split_ticket_or_answer_appears_in_the_prompts() -> None:
    if not SPLITS.is_file():
        pytest.skip("data/splits.json not generated")
    test_ids = json.loads(SPLITS.read_text())["test"]
    prompt_sources = [APP / "agent" / "prompts.py", *sorted((APP / "agent").glob("examples*"))]
    text = "\n".join(p.read_text() for p in prompt_sources if p.is_file())
    leaked = [tid for tid in test_ids if re.search(rf"\b{re.escape(tid)}\b", text)]
    assert leaked == [], f"test-split tickets appear in the prompts: {leaked}"
    # Entity names from test tickets (their titles) must not appear either: catches an
    # example copied from a test ticket under a different ID.
    tickets = REPO / "data" / "gen" / "tickets"
    for tid in test_ids:
        ticket = json.loads((tickets / f"{tid}.json").read_text())
        codes = {
            w for w in re.findall(r"\b[A-Z0-9_]{6,}\b", ticket["title"]) if re.search(r"\d", w)
        }
        assert not any(c in text for c in codes), f"{tid}: {codes & set(text.split())} in prompts"
