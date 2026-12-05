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
from app.agent.tools import TOOL_SPECS
from app.fixes.context import FixContext
from app.landscape import TableSchema
from app.models import DiagnosisDraft, EvidenceRecord, Ticket

LANDSCAPE_SYSTEM = "S4-PRD"
LANDSCAPE_NOTE = (
    f"You can only inspect a read-only snapshot of system {LANDSCAPE_SYSTEM} taken on 2026-12-03. "
    "It holds config tables, user authorizations, master data, IDocs, SM37 job logs, the SM21 "
    "system log and ST22 short dumps. There is no performance data (no ST03/STAD) and no source code."
)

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

# One worked example per category, written against dev tickets (filled in from the dev split).
WORKED_EXAMPLES: dict[str, str] = {}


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


PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "reasoning": {"type": "string"},
        "calls": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"tool": {"type": "string"}, "args": {"type": "object"}},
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
) -> str:
    """Ask the model which read-only tools to call next (``feedback``: why the last reply failed).

    ``evidence`` should already be ranked and trimmed (see ``evidence_rank``).
    """
    tools = "\n".join(f"- {t.signature}: {t.purpose}" for t in TOOL_SPECS)
    note_text = "\n".join(f"- {n}" for n in notes) or "(none)"
    return f"""You are an SAP application-management L2 consultant investigating a support ticket.
{LANDSCAPE_NOTE}

{_ticket_block(ticket)}

Read-only tools you can call:
{tools}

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


def diagnose_prompt(
    ticket: Ticket,
    refs: References,
    schemas: list[TableSchema],
    writable: list[str],
    feedback: str | None = None,
) -> str:
    """Ask for the diagnosis only (no fix), answering with numbers from the two lists."""
    retry = (
        f"\nYOUR PREVIOUS ANSWER WAS REJECTED:\n{feedback}\nFix these problems in this answer.\n"
        if feedback
        else ""
    )
    schema_text = "\n".join(f"- {s.render()}" for s in schemas) or "(no tables in the evidence)"
    return f"""You are an SAP application-management L2 consultant. Diagnose this ticket using ONLY
the evidence below. {LANDSCAPE_NOTE}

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
{_examples()}{retry}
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
   {LANDSCAPE_SYSTEM}, set "escalate": true, root_cause_object_index null, category "unknown"
   if unsure, and write escalation_reason as a handover note for a human consultant: what you
   checked, what you found, what to check next.
Do not propose a fix yet; that is a separate step.

Reply with one JSON object and nothing else:
{{"root_cause": "... [E1] ...", "root_cause_category": "...", "root_cause_object_index": 1,
 "evidence": [{{"ref": 1, "why": "..."}}], "confidence": 0.0, "escalate": false,
 "escalation_reason": null}}"""


# --------------------------------------------------------------------------- fix

_OP_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "op": {"type": "string", "enum": ["insert_row", "update_row", "add_auth_value"]},
        "table": {"type": "string"},
        "key": {"type": "object"},
        "values": {"type": "object"},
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
