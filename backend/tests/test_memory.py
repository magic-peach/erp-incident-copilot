"""Learning from approved fixes (MEMORY=on): retrieval, citation rule, API, isolation."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agent.prompts import diagnose_prompt
from app.agent.reasoner import check_citations
from app.agent.refs import References
from app.config import Features, load_settings
from app.main import create_app
from app.memory import FixMemory, MemoryEntry
from app.models import Citation, DiagnosisDraft, EvidenceRecord, Ticket


def _entry(n: int, ticket: str, text: str, *, rolled_back: bool = False) -> MemoryEntry:
    return MemoryEntry(
        number=n,
        ticket_id=ticket,
        ticket_text=text,
        category="config",
        root_cause_object="T001K/BWKEY=1100",
        fix_type="insert_row",
        change_set=[{"op": "insert_row", "table": "T001K", "key": {"BWKEY": "1100"}}],
        summary="Valuation area 1100 was missing [config:T001K/BWKEY=1100#absent].",
        rolled_back=rolled_back,
    )


def test_bm25_ranks_by_overlap_and_skips_the_same_ticket() -> None:
    mem = FixMemory(
        [
            _entry(1, "T-1", "Goods receipt failing in new plant 1100"),
            _entry(2, "T-2", "Sales orders have no price"),
            _entry(3, "T-3", "Goods receipt failing in plant 1200", rolled_back=True),
        ]
    )
    hits = mem.search("goods receipt fails for plant 1100", exclude_ticket="T-3")
    # Entry 2 shares a single word with the query, which is not enough to count as similar.
    assert [e.number for e, _ in hits] == [1]
    assert mem.search("completely unrelated words") == []
    # Sharing only words like "the" and "in" is no similarity.
    lone = FixMemory([_entry(9, "T-9", "Month-end close batch did not run in the night")])
    assert lone.search("Goods receipt failing in the new plant") == []
    # One shared word, or only filler, is not enough either.
    assert lone.search("Please check the batch, it worked last night") == []
    assert [e.ticket_id for e, _ in lone.search("Month-end batch stopped")] == ["T-9"]
    rec = _entry(3, "T-3", "x", rolled_back=True).record()
    assert rec.id == "memory:FIX-0003" and "ROLLED BACK" in rec.text
    assert "[config:" not in rec.text  # citations of the old ticket are not shown


def _draft(root_cause: str, evidence: list[str]) -> DiagnosisDraft:
    return DiagnosisDraft(
        ticket_id="T-1",
        root_cause=root_cause,
        root_cause_category="config",
        root_cause_object="T001K/BWKEY=1100",
        evidence=[Citation(id=i, why="x") for i in evidence],
        confidence=0.9,
    )


def _pool(*ids: str) -> dict[str, EvidenceRecord]:
    return {i: EvidenceRecord(id=i, source="x", text="x") for i in ids}


CUR = "config:T001K/BWKEY=1100#absent"
MEM = "memory:FIX-0001"


def test_a_sentence_needs_current_evidence_besides_a_past_fix() -> None:
    pool = _pool(CUR, MEM)
    only_memory = check_citations(_draft(f"Same as before [{MEM}].", [MEM]), pool)
    assert any("cites only past fixes" in p for p in only_memory)
    assert any("evidence lists only past fixes" in p for p in only_memory)
    both = _draft(f"Valuation area 1100 is missing [{CUR}] [{MEM}].", [CUR, MEM])
    assert check_citations(both, pool) == []


def test_the_memory_rule_appears_only_when_a_past_fix_is_shown() -> None:
    ticket = Ticket(
        id="T-1",
        title="t",
        description="d",
        reported_by="r",
        priority="P2",
        system="S4-PRD",
        created_at="2026-12-01T10:00:00+05:30",
    )
    cur = EvidenceRecord(id=CUR, source="config", text="absent")
    plain = References.build([cur], [cur])
    with_mem = References.build([cur, _entry(1, "T-9", "x").record()], [cur])
    assert "Past fix FIX" not in diagnose_prompt(ticket, plain, [], [])
    assert "Past fix FIX" in diagnose_prompt(ticket, with_mem, [], [])


def _client(tmp_path: Path, memory: bool) -> TestClient:
    base = load_settings()
    settings = replace(
        base,
        runtime_dir=tmp_path / "runtime",
        llm_provider="mock",
        features=replace(base.features, memory=memory),
    )
    return TestClient(create_app(settings))


def _approve(client: TestClient, ticket: str) -> int:
    pid: int = client.post(f"/tickets/{ticket}/investigate").json()["id"]
    r = client.post(f"/proposals/{pid}/decision", json={"decision": "approve", "comment": "ok"})
    assert r.json()["status"] == "applied"
    return pid


def test_approved_and_rolled_back_fixes_reach_the_next_investigation(tmp_path: Path) -> None:
    client = _client(tmp_path, memory=True)
    pid = _approve(client, "T-1102")
    client.post(f"/proposals/{pid}/rollback", json={"actor": "asha"})
    library = client.get("/fixes").json()
    assert library[0]["id"] == f"memory:FIX-{pid:04d}" and library[0]["rolled_back"] is True

    proposal = client.post("/tickets/T-1105/investigate").json()
    found = [t for t in proposal["investigation"]["tool_results"] if t["tool"] == "similar_fixes"]
    assert found and found[0]["records"][0]["data"]["rolled_back"] is True
    # A memory record is never the root-cause object and never cited alone.
    d = proposal["investigation"]["diagnosis"]
    assert not (d["root_cause_object"] or "").startswith("memory:")
    similar = client.get(f"/proposals/{proposal['id']}/similar").json()
    assert similar and similar[0]["ticket_id"] == "T-1102"
    tool_calls = [e for e in client.get("/audit").json() if e["action"] == "tool_call"]
    assert any(e["detail"]["tool"] == "similar_fixes" for e in tool_calls)


def test_memory_off_adds_nothing_and_a_new_runtime_starts_empty(tmp_path: Path) -> None:
    off = _client(tmp_path / "a", memory=False)
    _approve(off, "T-1102")
    proposal = off.post("/tickets/T-1105/investigate").json()
    assert all(t["tool"] != "similar_fixes" for t in proposal["investigation"]["tool_results"])
    assert _client(tmp_path / "b", memory=True).get("/fixes").json() == []


def test_memory_is_off_by_default() -> None:
    assert Features().memory is False
    assert "memory" not in Features().label()
    assert Features(memory=True).label() == "memory"


@pytest.mark.parametrize("n", [1, 12])
def test_fix_ids_are_zero_padded(n: int) -> None:
    assert _entry(n, "T", "x").id == f"memory:FIX-{n:04d}"
