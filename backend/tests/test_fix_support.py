"""Tests for evidence ranking, fix context and landscape-derived fix suggestions."""

from __future__ import annotations

from app.agent.evidence_rank import rank_evidence, ticket_terms
from app.agent.tools import ToolBox
from app.fixes.context import build_fix_context
from app.fixes.planner import check_change_set
from app.fixes.suggest import canonical, suggest_fixes
from app.models import EvidenceRecord, InsertRow, Ticket

from .conftest import TICKETS


def _ticket(tid: str) -> Ticket:
    return Ticket.model_validate_json((TICKETS / f"{tid}.json").read_text())


def _rec(i: str, text: str, source: str = "X") -> EvidenceRecord:
    return EvidenceRecord(id=i, source=source, text=text)


def test_ticket_terms_keep_codes_and_drop_filler() -> None:
    terms = ticket_terms(_ticket("T-1102"))
    assert "1100" in terms and "migo" in terms
    assert "the" not in terms and "error" not in terms


def test_rank_puts_ticket_objects_and_errors_first_and_keeps_cited() -> None:
    ticket = _ticket("T-1102")
    noise = [_rec(f"config:T001W/WERKS={n}", f"T001W/WERKS={n}: NAME1=Plant") for n in range(50)]
    hit = _rec("config:T001K/BWKEY=1100#absent", "No row in T001K for BWKEY=1100")
    cited = noise[3]
    ranked = rank_evidence([*noise, hit], ticket, top_k=5, keep=[cited.id])
    ids = [r.id for r in ranked]
    assert len(ranked) == 5 and ids[0] == cited.id and hit.id in ids


def test_rank_truncates_long_texts() -> None:
    ranked = rank_evidence([_rec("a", "x" * 500)], _ticket("T-1102"), top_k=5)
    assert len(ranked[0].text) == 200


def test_fix_context_shows_schema_absent_row_and_transport(tools: ToolBox) -> None:
    ctx = build_fix_context(tools.ls, "T001K/BWKEY=1100")
    assert ctx.current is None and ctx.schema is not None and ctx.schema.key == ["BWKEY"]
    assert any(h["source"] == "E070" and h["TRKORR"] == "DEVK900806" for h in ctx.history)
    assert ctx.related  # siblings to copy from
    assert "row does not exist" in ctx.render()


def test_fix_context_for_unknown_object(tools: ToolBox) -> None:
    ctx = build_fix_context(tools.ls, "not an object")
    assert ctx.schema is None and ctx.problem


def test_suggestions_revert_a_change_document(tools: ToolBox) -> None:
    # USR02 BATCH_MM was locked by change document 0000771402 (UFLAG 0 -> 64).
    sugg = suggest_fixes(tools.ls, "USR02/BNAME=BATCH_MM")
    revert = [s for s in sugg if s.kind == "revert"]
    assert revert and revert[0].change_set[0].model_dump()["new"] == "0"


def test_suggestions_restore_a_deleted_row(tools: ToolBox) -> None:
    sugg = suggest_fixes(tools.ls, "VARID/REPORT=ZFI_PERIOD_CLOSE,VARIANT=MEC_2026")
    assert sugg[0].kind == "revert" and sugg[0].change_set[0].op == "insert_row"


def test_suggestions_from_su53(tools: ToolBox) -> None:
    obj = "AGR_1251/AGR_NAME=Z_MM_PO_RELEASE,FIELD=FRGCO,OBJECT=M_EINK_FRG"
    sugg = suggest_fixes(tools.ls, obj)
    su53 = [s for s in sugg if s.kind == "su53"]
    assert su53 and su53[0].change_set[0].model_dump()["value"] == "02"


def test_every_suggestion_passes_the_dry_run(tools: ToolBox) -> None:
    for obj in ["T001K/BWKEY=1100", "EDPP1/PARNUM=BANK_NB01,PARTYP=B", "LFA1/LIFNR=100512"]:
        for s in suggest_fixes(tools.ls, obj):
            assert check_change_set(s.change_set, tools.ls) == []


def test_canonical_ignores_order_and_types() -> None:
    a = [InsertRow(table="T", key={"A": "1"}, values={"N": 1})]
    b = [InsertRow(table="T", key={"A": "1"}, values={"N": "1"})]
    assert canonical(a) == canonical(b)


def test_pricing_file_loads_and_costs_tokens() -> None:
    from app.pricing import load_prices

    prices = load_prices()
    assert prices["llama3.1:8b"].cost(1000, 1000) == 0.0
    sonnet = prices["claude-sonnet-5-5"]
    assert sonnet.cost(1_000_000, 0) == sonnet.input and sonnet.source.startswith("https://")
