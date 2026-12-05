"""Prompt text for the planner and the reasoner, and parsing of model replies."""

from __future__ import annotations

import json
import re
from typing import Any

from app.agent.tools import TOOL_SPECS
from app.models import EvidenceRecord, Ticket

LANDSCAPE_SYSTEM = "S4-PRD"
LANDSCAPE_NOTE = (
    f"You can only inspect a read-only snapshot of system {LANDSCAPE_SYSTEM} taken on 2026-12-03. "
    "It holds config tables, user authorizations, master data, IDocs, SM37 job logs, the SM21 "
    "system log and ST22 short dumps. There is no performance data (no ST03/STAD) and no source code."
)


def _ticket_block(ticket: Ticket) -> str:
    return (
        f"Ticket {ticket.id} ({ticket.priority}, system {ticket.system}, "
        f"reported by user {ticket.reported_by} at {ticket.created_at})\n"
        f"Title: {ticket.title}\n"
        f"Description: {ticket.description}"
    )


def format_evidence(records: list[EvidenceRecord], limit: int = 120) -> str:
    """One line per record: ``[id] text``. Keeps the most recent ``limit`` records."""
    if not records:
        return "(none yet)"
    shown = records[-limit:]
    lines = [f"[{r.id}] {r.text[:300]}" for r in shown]
    if len(records) > limit:
        lines.insert(0, f"({len(records) - limit} older records omitted)")
    return "\n".join(lines)


def plan_prompt(
    ticket: Ticket,
    evidence: list[EvidenceRecord],
    notes: list[str],
    budget_left: int,
    feedback: str | None = None,
) -> str:
    """Ask the model which read-only tools to call next (``feedback``: why the last reply failed)."""
    tools = "\n".join(f"- {t.signature}: {t.purpose}" for t in TOOL_SPECS)
    note_text = "\n".join(f"- {n}" for n in notes) or "(none)"
    return f"""You are an SAP application-management L2 consultant investigating a support ticket.
{LANDSCAPE_NOTE}

{_ticket_block(ticket)}

Read-only tools you can call:
{tools}

Evidence collected so far:
{format_evidence(evidence)}

Tool notes so far:
{note_text}

You may make at most {budget_left} more tool calls in total. Users often describe symptoms
wrongly, so check the actual logs and tables instead of trusting the ticket's theory.
Look for the specific failing object (job run, IDoc, user's SU53 check, missing row) and then
for what changed it (CDHDR change log, E070 transports).

{f"YOUR PREVIOUS REPLY WAS NOT VALID JSON ({feedback}). Reply with valid JSON only." if feedback else ""}
The tools are not available as function calls: do not invoke them. Write the calls you want
in the JSON below and they will be run for you.
Reply with one JSON object and nothing else:
{{"reasoning": "<one sentence>", "calls": [{{"tool": "<name>", "args": {{...}}}}], "done": <true if you have enough evidence>}}"""


def diagnose_prompt(
    ticket: Ticket, evidence: list[EvidenceRecord], feedback: str | None = None
) -> str:
    """Ask the model for the structured diagnosis."""
    retry = (
        f"\nYOUR PREVIOUS ANSWER WAS REJECTED:\n{feedback}\nFix these problems in this answer.\n"
        if feedback
        else ""
    )
    return f"""You are an SAP application-management L2 consultant. Diagnose this ticket using ONLY
the evidence below. {LANDSCAPE_NOTE}

{_ticket_block(ticket)}

Evidence (cite by the ID in brackets):
{format_evidence(evidence, limit=200)}
{retry}
Rules:
1. Every sentence of root_cause must cite at least one evidence ID inline, in square brackets,
   e.g. "Plant 9100 has no valuation area assignment [config:T001K/BWKEY=9100#absent]."
   The examples in these rules are made up: only cite IDs that appear in the evidence list
   above, copied exactly. Never invent IDs.
2. root_cause_object is the table part of the ID of the record that is wrong or missing,
   without the prefix and without "#absent": e.g. "T001K/BWKEY=9100", "USR02/BNAME=SOMEUSER",
   "AGR_1251/AGR_NAME=Z_SOME_ROLE,FIELD=WERKS,OBJECT=M_SOME_OBJ".
3. root_cause_category: job (background job failed because of its variant, step user or spool),
   config (customizing table entry missing or wrong), auth (role lacks an authorization value),
   interface (IDoc failed because of partner profile, partner status or message type mapping),
   master_data (material/vendor/customer data missing or blocked), unknown.
4. proposed_fix.change_set is a list of minimal structured operations, never code:
   {{"op": "insert_row", "table": "T001K", "key": {{"BWKEY": "9100"}}, "values": {{"BUKRS": "9000"}}}}
   {{"op": "update_row", "table": "T001W", "key": {{"WERKS": "9100"}}, "field": "NAME1", "old": "Old", "new": "New"}}
   {{"op": "add_auth_value", "role": "Z_SOME_ROLE", "object": "M_SOME_OBJ", "field": "WERKS", "value": "9100"}}
   Take values from the evidence (old values in the CDHDR change log, sibling rows, transport texts).
   "type" is the op of the main change (insert_row, update_row or add_auth_value).
5. confidence is 0.0-1.0: how sure you are that root cause AND fix are right.
6. If the evidence does not show the cause, or the ticket is about a system other than
   {LANDSCAPE_SYSTEM}, set "escalate": true, "proposed_fix": null, category "unknown" if unsure,
   and write escalation_reason as a handover note for a human consultant: what you checked,
   what you found, what to check next.

Reply with one JSON object and nothing else:
{{"ticket_id": "{ticket.id}", "root_cause": "...", "root_cause_category": "...",
 "root_cause_object": "..." or null, "evidence": [{{"id": "...", "why": "..."}}],
 "proposed_fix": {{"type": "...", "description": "...", "change_set": [...]}} or null,
 "confidence": 0.0, "escalate": false, "escalation_reason": null}}"""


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
