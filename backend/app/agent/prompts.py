"""Prompt text for the planner, the diagnosis call and the fix call, their JSON
schemas, and parsing of model replies.

Worked examples in this file come from **dev** tickets only (``data/splits.json``).
A test fails if a test-split ticket ID or ground-truth object appears here.
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.agent.refs import References
from app.agent.tools import TOOL_SPECS, ToolSpec
from app.fixes.context import FixContext
from app.landscape import TableSchema
from app.models import DiagnosisDraft, EvidenceRecord, Ticket

LANDSCAPE_SYSTEM = "S4-PRD"
LANDSCAPE_NOTE = (
    f"You can only inspect a read-only snapshot of system {LANDSCAPE_SYSTEM} taken on 2026-12-03. "
    "It holds config tables, user authorizations, master data, IDocs, SM37 job logs, the SM21 "
    "system log and ST22 short dumps. There is no performance data (no ST03/STAD) and no source code."
)

# Added to the landscape note only when the snapshot also holds the connected systems.
CROSS_NOTE = (
    " The snapshot also holds two connected systems: the planning system PLAN (tables PLAN_*, "
    "evidence IDs plan:...) and the warehouse system WMS (tables WMS_*, IDs wms:...). A ticket "
    "can show a symptom in one system while the cause is in another: follow the interface to "
    "the system where the data is wrong. The root cause and the fix are in that one system; "
    "a fix never changes two systems."
)
CROSS_SYSTEMS = f"{LANDSCAPE_SYSTEM}, PLAN or WMS"


def _is_cross(writable: list[str]) -> bool:
    return any(t.startswith(("PLAN_", "WMS_")) for t in writable)


# One short investigation path per category: what to look at, in order.
PLAYBOOKS: dict[str, str] = {
    "job": "SM37 log of the failing run (get_job_log) -> the step's variant (VARID) or step user "
    "(get_user_authorizations: USR02 lock flag UFLAG, validity GLTGB) or a dump (ST22: exhausted "
    "number range in NRIV) -> CDHDR/E070 for what changed it.",
    "config": "the error text (search_logs, ST22) -> the customizing row it names (lookup_config: "
    "T001K, NRIV, T007A, T030, A305...) -> an #absent record or a wrong value -> E070 transports "
    "(not imported to PRD) or CDHDR (deleted/changed) for why.",
    "auth": "get_user_authorizations for the user who hit the error -> the SU53 failed check "
    "(object and field value) -> the user's role in AGR_1251 that lacks that value. Recent "
    "role changes are in CDHDR (TABNAME=AGR_USERS or AGR_1251).",
    "interface": "the IDoc number or partner -> get_idoc_status (status 51/56 text) -> partner "
    "profile EDPP1 (STATUS) and inbound parameters EDP21 (partner/message type) or message type "
    "EDIMSG -> CDHDR/E070 for what changed it.",
    "master_data": "the material/vendor/customer and org level in the error -> get_master_data "
    "with org (an #absent org-level record, or a block flag like SPERR/SPERM/ZAHLS/AUFSD/LVORM) -> "
    "CDHDR for who set the block and why.",
}

# One worked example per category, each taken from a dev-split ticket (never from the
# test split: tests/test_isolation.py checks). Those tickets are flagged in eval reports,
# since the model has seen their answer.
EXAMPLE_TICKETS = ("T-2077", "T-2065", "T-2023", "T-2042", "T-2005")
WORKED_EXAMPLES: dict[str, str] = {
    "job": (
        "Ticket: job ZHR_CLEARING_35 cancelled for several nights; nobody changed the job.\n"
        "E1 SM37 log: 'Step 001: user KVERMA is not valid (validity period ended)'. "
        "E2 USR02/BNAME=KVERMA: UFLAG=0, GLTGB=20261119. "
        "E3 CDHDR: SU01 changed USR02 BNAME=KVERMA field GLTGB 99991231 -> 20261119 (leaver process).\n"
        "Diagnosis: the step user's validity ended [E1][E2], set by a leaver change [E3]; "
        "category job, object USR02/BNAME=KVERMA, confidence 0.85.\n"
        "Fix: update_row USR02 {BNAME: KVERMA} GLTGB old 20261119 new 99991231 (or assign a "
        "technical user; say so in the description)."
    ),
    "config": (
        "Ticket: invoice posting in company code 5885 fails with a number range error.\n"
        "E1 SM21: 'FB60: no number range interval 51 for object RF_BELEG, company code 5885, "
        "year 2026'. E2 NRIV/...,SUBOBJECT=5885,TOYEAR=2026#absent (row does not exist). "
        "E3 NRIV/...,SUBOBJECT=5885,TOYEAR=2025: FROMNUMBER=5100000000, TONUMBER=5199999999.\n"
        "Diagnosis: the 2026 interval was never created [E1][E2]; 2025 exists [E3]; category "
        "config, object the absent 2026 NRIV row, confidence 0.9.\n"
        "Fix: insert_row NRIV with the 2026 key and the 2025 bounds, NRLEVEL at FROMNUMBER."
    ),
    "auth": (
        "Ticket: user GIYER can't create purchase orders for plant 1410 in ME21N.\n"
        "E1 SU53 GIYER: 'authorization check failed for object M_BEST_WRK (WERKS=1410, "
        "ACTVT=01), rc=4'. E2 AGR_1251 Z_MM_BUY_65 / M_BEST_WRK / WERKS: VALUES=['1420'] "
        "(GIYER has role Z_MM_BUY_65).\n"
        "Diagnosis: the role lacks WERKS 1410 [E1][E2]; category auth, object "
        "AGR_1251/AGR_NAME=Z_MM_BUY_65,FIELD=WERKS,OBJECT=M_BEST_WRK, confidence 0.9.\n"
        "Fix: add_auth_value role Z_MM_BUY_65, object M_BEST_WRK, field WERKS, value 1410."
    ),
    "interface": (
        "Ticket: EDI orders from customer 330504 stopped; IDoc 6007 has an error.\n"
        "E1 IDoc 6007 status 56: 'EDI: partner CUST_330504 is not active'. "
        "E2 EDPP1/PARNUM=CUST_330504,PARTYP=KU: STATUS=I. E3 CDHDR: WE20 changed EDPP1 "
        "STATUS A -> I (partner migration test).\n"
        "Diagnosis: the partner profile was deactivated [E1][E2][E3]; category interface, object "
        "EDPP1/PARNUM=CUST_330504,PARTYP=KU, confidence 0.9.\n"
        "Fix: update_row EDPP1 {PARNUM: CUST_330504, PARTYP: KU} STATUS old I new A."
    ),
    "master_data": (
        "Ticket: vendor 105283 wasn't paid by today's payment run.\n"
        "E1 SM37 F110 log: 'Vendor 105283: payment block A, items not paid'. "
        "E2 LFB1/BUKRS=1000,LIFNR=105283: ZAHLS=A. E3 CDHDR: XK05 set ZAHLS '' -> A (pending "
        "bank detail verification); a later change document records the bank details as verified.\n"
        "Diagnosis: a payment block left in place after the reason was cleared [E1][E2][E3]; "
        "category master_data, object LFB1/BUKRS=1000,LIFNR=105283, confidence 0.85.\n"
        "Fix: update_row LFB1 {LIFNR: 105283, BUKRS: 1000} ZAHLS old A new ''."
    ),
}


def _ticket_block(ticket: Ticket) -> str:
    return (
        f"Ticket {ticket.id} ({ticket.priority}, system {ticket.system}, "
        f"reported by user {ticket.reported_by} at {ticket.created_at})\n"
        f"Title: {ticket.title}\n"
        f"Description: {ticket.description}"
    )


def format_evidence(records: list[EvidenceRecord]) -> str:
    """One line per record: ``[id] text``."""
    if not records:
        return "(none yet)"
    return "\n".join(f"[{r.id}] {r.text}" for r in records)


def _playbooks() -> str:
    lines = [f"- {cat}: {text}" for cat, text in PLAYBOOKS.items()]
    return "\n".join(lines)


def _examples() -> str:
    if not WORKED_EXAMPLES:
        return ""
    body = "\n\n".join(f"Example ({cat}):\n{text}" for cat, text in WORKED_EXAMPLES.items())
    return f"\nWorked examples from other tickets (different objects; do not copy their IDs):\n{body}\n"


# --------------------------------------------------------------------------- plan


_STR: dict[str, Any] = {"type": "string"}
_MAP: dict[str, Any] = {"type": "object", "additionalProperties": {"type": "string"}}
# Every tool argument, all optional. A bare {"type": "object"} reads as "no fields" to
# Gemini's structured output, which then always returns "args": {}.
TOOL_ARGS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "job_name": _STR,
        "date": _STR,
        "date_range": _STR,
        "program": _STR,
        "table": _STR,
        "filters": _MAP,
        "user": _STR,
        "idoc_number": _STR,
        "object_type": _STR,
        "key": _STR,
        "org": _MAP,
        "query": _STR,
    },
}

PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "reasoning": {"type": "string"},
        "calls": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"tool": {"type": "string"}, "args": TOOL_ARGS_SCHEMA},
                "required": ["tool", "args"],
            },
        },
        "done": {"type": "boolean"},
    },
    "required": ["reasoning", "calls", "done"],
}


def plan_prompt(
    ticket: Ticket,
    evidence: list[EvidenceRecord],
    notes: list[str],
    budget_left: int,
    feedback: str | None = None,
    tools: list[ToolSpec] | None = None,
) -> str:
    """Ask the model which read-only tools to call next (``feedback``: why the last reply failed).

    ``evidence`` should already be ranked and trimmed (see ``evidence_rank``).
    """
    specs = tools if tools is not None else TOOL_SPECS
    cross = any(t.name in ("lookup_planning", "lookup_wms") for t in specs)
    tool_text = "\n".join(f"- {t.signature}: {t.purpose}" for t in specs)
    note_text = "\n".join(f"- {n}" for n in notes) or "(none)"
    return f"""You are an SAP application-management L2 consultant investigating a support ticket.
{LANDSCAPE_NOTE}{CROSS_NOTE if cross else ""}

{_ticket_block(ticket)}

Read-only tools you can call:
{tool_text}

Most relevant evidence collected so far:
{format_evidence(evidence)}

Tool notes so far:
{note_text}

Investigation playbooks by category:
{_playbooks()}

You may make at most {budget_left} more tool calls in total. Users often describe symptoms
wrongly, so check the actual logs and tables instead of trusting the ticket's theory.
Look for the specific failing object (job run, IDoc, user's SU53 check, missing row) and then
for what changed it (CDHDR change log, E070 transports).

{f"YOUR PREVIOUS REPLY WAS NOT VALID JSON ({feedback}). Reply with valid JSON only." if feedback else ""}
The tools are not available as function calls: do not invoke them. Write the calls you want
in the JSON below and they will be run for you.
Reply with one JSON object and nothing else:
{{"reasoning": "<one sentence>", "calls": [{{"tool": "<name>", "args": {{...}}}}], "done": <true if you have enough evidence>}}"""


# --------------------------------------------------------------------------- diagnose

CATEGORIES = ["job", "config", "auth", "interface", "master_data", "unknown"]

DIAGNOSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "root_cause": {"type": "string"},
        "root_cause_category": {"type": "string", "enum": CATEGORIES},
        "root_cause_object_index": {"type": ["integer", "null"]},
        "evidence": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"ref": {"type": "integer"}, "why": {"type": "string"}},
                "required": ["ref", "why"],
            },
        },
        "confidence": {"type": "number"},
        "escalate": {"type": "boolean"},
        "escalation_reason": {"type": ["string", "null"]},
    },
    "required": [
        "root_cause",
        "root_cause_category",
        "root_cause_object_index",
        "evidence",
        "confidence",
        "escalate",
        "escalation_reason",
    ],
}


# HYBRID=on: the same reply plus a verdict on each rule candidate.
DIAGNOSE_HYBRID_SCHEMA: dict[str, Any] = {
    **DIAGNOSE_SCHEMA,
    "properties": {
        **DIAGNOSE_SCHEMA["properties"],
        "candidate_verdicts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "candidate": {"type": "string"},
                    "verdict": {"type": "string", "enum": ["confirm", "reject"]},
                    "why": {"type": "string"},
                },
                "required": ["candidate", "verdict", "why"],
            },
        },
        "chosen_candidate": {"type": ["string", "null"]},
    },
    "required": [*DIAGNOSE_SCHEMA["required"], "candidate_verdicts", "chosen_candidate"],
}


def _candidates_block(candidates: list[str] | None) -> str:
    if not candidates:
        return ""
    body = "\n".join(candidates)
    return f"""
Rule-based candidates. A rule set proposed these from the same evidence. Rules are often
fooled by a misleading symptom or by a decoy in the logs, so check each one against the
evidence before you use it:
{body}
For each candidate give a verdict in candidate_verdicts ("confirm" if the evidence supports
it, "reject" if it contradicts or doesn't explain the ticket), citing evidence numbers in
"why". Then give your own final diagnosis below: you may keep a confirmed candidate (set
chosen_candidate to its ID), edit one, or give a different answer (chosen_candidate null)
if every candidate is contradicted by the evidence. Your final answer is checked exactly like
any other answer.
"""


def diagnose_prompt(
    ticket: Ticket,
    refs: References,
    schemas: list[TableSchema],
    writable: list[str],
    feedback: str | None = None,
    candidates: list[str] | None = None,
) -> str:
    """Ask for the diagnosis only (no fix), answering with numbers from the two lists."""
    retry = (
        f"\nYOUR PREVIOUS ANSWER WAS REJECTED:\n{feedback}\nFix these problems in this answer.\n"
        if feedback
        else ""
    )
    schema_text = "\n".join(f"- {s.render()}" for s in schemas) or "(no tables in the evidence)"
    cross = _is_cross(writable)
    return f"""You are an SAP application-management L2 consultant. Diagnose this ticket using ONLY
the evidence below. {LANDSCAPE_NOTE}{CROSS_NOTE if cross else ""}

{_ticket_block(ticket)}

Evidence (cite by number, like [E3]):
{refs.render_evidence()}

Candidate objects (the root cause is one of these; answer with its number):
{refs.render_objects()}

Schemas of the tables in the evidence:
{schema_text}

Tables a fix can change: {", ".join(writable)}.
CDHDR (change documents) and E070 (transports) are read-only history: use them to explain
what changed, never as the root-cause object.

Investigation playbooks by category:
{_playbooks()}
{_examples()}{_candidates_block(candidates)}{retry}
Rules:
1. Every sentence of root_cause must cite at least one evidence number inline, like
   "The step user is locked [E2]." Only cite numbers from the evidence list.
2. root_cause_object_index is the number of the candidate object (O1, O2, ...) that is wrong or
   missing and must be changed to fix the ticket: a row in a table a fix can change.
3. root_cause_category: job (background job failed because of its variant, step user or spool),
   config (customizing table entry missing or wrong), auth (role lacks an authorization value),
   interface (IDoc failed because of partner profile, partner status or message type mapping),
   master_data (material/vendor/customer data missing or blocked), unknown.
4. evidence lists the numbers of the records that support the root cause, with a short why.
5. confidence is 0.0-1.0: how sure you are that the root cause and object are right.
6. If the evidence does not show the cause, or the ticket is about a system other than
   {CROSS_SYSTEMS if cross else LANDSCAPE_SYSTEM}, set "escalate": true, root_cause_object_index null, category "unknown"
   if unsure, and write escalation_reason as a handover note for a human consultant: what you
   checked, what you found, what to check next.
{_memory_rule(refs)}Do not propose a fix yet; that is a separate step.

Reply with one JSON object and nothing else:
{{"root_cause": "... [E1] ...", "root_cause_category": "...", "root_cause_object_index": 1,
 "evidence": [{{"ref": 1, "why": "..."}}], "confidence": 0.0, "escalate": false,
 "escalation_reason": null{_candidate_fields(candidates)}}}"""


def _memory_rule(refs: References) -> str:
    if not any(r.id.startswith("memory:") for r in refs.evidence):
        return ""
    return """7. Records that start "Past fix FIX-..." are earlier fixes in this landscape. They can
   point you to where to look, but they are not evidence about this ticket: every sentence
   of root_cause must also cite a current record, and a fix marked ROLLED BACK did not work.
"""


def _candidate_fields(candidates: list[str] | None) -> str:
    if not candidates:
        return ""
    return (
        ',\n "candidate_verdicts": [{"candidate": "C1", "verdict": "confirm", "why": "... [E2]"}],'
        '\n "chosen_candidate": "C1"'
    )


# --------------------------------------------------------------------------- fix

_OP_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "op": {"type": "string", "enum": ["insert_row", "update_row", "add_auth_value"]},
        "table": {"type": "string"},
        # Maps, not bare objects: Gemini reads a bare object as "no fields" and returns {}.
        "key": _MAP,
        "values": {"type": "object", "additionalProperties": {}},
        "field": {"type": "string"},
        "old": {},
        "new": {},
        "role": {"type": "string"},
        "object": {"type": "string"},
        "value": {"type": "string"},
    },
    "required": ["op"],
}

FIX_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "suggestion": {"type": ["string", "null"]},
        "type": {"type": "string", "enum": ["insert_row", "update_row", "add_auth_value"]},
        "description": {"type": "string"},
        "change_set": {"type": "array", "items": _OP_SCHEMA},
    },
    "required": ["suggestion", "type", "description", "change_set"],
}


def fix_prompt(
    ticket: Ticket,
    draft: DiagnosisDraft,
    context: FixContext,
    suggestions: list[str],
    writable: list[str],
    feedback: str | None = None,
) -> str:
    """Ask for the change set that fixes the diagnosed object."""
    retry = (
        f"\nYOUR PREVIOUS CHANGE SET FAILED THE DRY RUN:\n{feedback}\n"
        "Fix exactly these problems in this answer.\n"
        if feedback
        else ""
    )
    sugg = (
        "\n".join(suggestions)
        if suggestions
        else "(none: no change document, SU53 check or similar row points at a fix)"
    )
    return f"""You are an SAP application-management L2 consultant writing the minimal fix for a
diagnosed ticket. The change is applied only after a human approves it.

{_ticket_block(ticket)}

Diagnosis ({draft.root_cause_category}, confidence {draft.confidence:.2f}):
{draft.root_cause}

{context.render()}

Suggestions computed from the landscape (you may use one, edit one, or write your own):
{sugg}

Tables a fix can change: {", ".join(writable)}. CDHDR and E070 are read-only history.
{retry}
Rules:
1. change_set is a list of minimal structured operations, never code:
   {{"op": "insert_row", "table": "<T>", "key": {{<every key field>: "<value>"}}, "values": {{<other columns>}}}}
   {{"op": "update_row", "table": "<T>", "key": {{<every key field>}}, "field": "<column>", "old": "<current value>", "new": "<value>"}}
   {{"op": "add_auth_value", "role": "<AGR_NAME>", "object": "<auth object>", "field": "<field>", "value": "<value>"}}
2. key must contain exactly the table's key fields. "old" must equal the current row's value.
   insert_row only for a row that does not exist; update_row only for one that does.
3. Use values from the current row, related rows, change history or suggestions, not guesses.
4. "type" is the op of the main change. "suggestion" is the suggestion ID you used (or edited),
   or null.

Reply with one JSON object and nothing else:
{{"suggestion": null, "type": "update_row", "description": "...", "change_set": [...]}}"""


# --------------------------------------------------------------------------- parsing

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def parse_json_object(text: str) -> dict[str, Any]:
    """Extract the first JSON object from a model reply (tolerates code fences and prose)."""
    fenced = _FENCE.search(text)
    candidate = fenced.group(1) if fenced else text
    start = candidate.find("{")
    if start < 0:
        raise ValueError("no JSON object in reply")
    obj, _ = json.JSONDecoder().raw_decode(candidate[start:])
    if not isinstance(obj, dict):
        raise ValueError("reply is not a JSON object")
    return obj


# --------------------------------------------------------------------------- verify

VERIFY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "checks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "ref": {"type": "string"},
                    "kind": {"type": "string", "enum": ["error", "context"]},
                    "explained": {"type": "boolean"},
                    "why": {"type": "string"},
                },
                "required": ["ref", "kind", "explained", "why"],
            },
        },
        "verdict": {"type": "string", "enum": ["accept", "reject"]},
    },
    "required": ["checks", "verdict"],
}


def verify_prompt(ticket: Ticket, root_cause: str, errors: list[str], diff: list[str]) -> str:
    """Ask whether the dry-run diff explains each cited error. It can only reject a fix."""
    error_lines = "\n".join(errors)
    diff_lines = "\n".join(diff) or "(no rows change)"
    return f"""You are reviewing a proposed fix before a consultant sees it. Be strict.

{_ticket_block(ticket)}

Diagnosis: {root_cause}

Records the diagnosis cites (V1, V2, ...):
{error_lines}

What the fix would change (dry run, before -> after):
{diff_lines}

Check EVERY record above:
1. "kind": "error" if it records a failure or symptom (an error message, a cancelled job, an
   error status, a failed authorization check); "context" if it is reference data shown to
   support the diagnosis (a master-data or config row, a change document).
2. For an error, "explained": true only if this change removes its cause, so that repeating
   the failed step would not produce this error again. The change usually edits a different
   row from the one the error is logged on (an IDoc error is fixed in its configuration, a
   cancelled job by fixing what it needed); that is expected and is not a reason to reject.
   Set "explained": false if the change leaves the cause in place, fixes something that would
   not produce this error, or you can't tell. For context records set "explained": true.
In "why", quote what in the record or the diff decides it.
verdict is "accept" only if every error is explained and at least one record is an error.

Reply with one JSON object and nothing else:
{{"checks": [{{"ref": "V1", "kind": "error", "explained": true, "why": "..."}}], "verdict": "accept"}}"""
