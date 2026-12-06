"""Rule-based stand-in for a model, used by ``MockProvider``.

It plays both roles: it picks tool calls from the ticket text and the evidence
so far, and it writes a diagnosis from the evidence. It sees exactly what a model
sees (the ticket and the tool results) and never the ground truth. The rules
encode ordinary SAP L2 habits: read the failing job log, the IDoc status text,
the user's SU53, then look for what changed in CDHDR/E070.

Because the same author wrote these rules and the dataset, its eval score is a
smoke test of the pipeline, not a measure of model quality.
"""

from __future__ import annotations

import itertools
import json
import re
from datetime import date, timedelta
from typing import Any

from app.landscape import parse_object_key

Record = dict[str, Any]
Call = dict[str, Any]

LANDSCAPE_SYSTEM = "S4-PRD"
JOB_WORDS = ("batch", "job", "run ", "report", "mrp", "billing")
IDOC_WORDS = ("edi", "idoc", "asn", "e-invoice", "electronic invoice", "plm", "payment advice")
STOP_TOKENS = {"Z", "ZFI", "ZSD", "ZMM", "ZHR", "SAP", "FOR", "DAILY", "NIGHTLY", "REPORT"}


# --------------------------------------------------------------------------- helpers


def _text(ticket: dict[str, Any]) -> str:
    return f"{ticket['title']} {ticket['description']}"


def _created(ticket: dict[str, Any]) -> date:
    return date.fromisoformat(ticket["created_at"][:10])


def _range(ticket: dict[str, Any], days: int = 6) -> str:
    end = _created(ticket)
    return f"{(end - timedelta(days=days)).isoformat()}..{end.isoformat()}"


def _object_of(evidence_id: str) -> str:
    return evidence_id.split(":", 1)[1].removesuffix("#absent")


def _key(call: Call) -> str:
    return json.dumps(call, sort_keys=True)


def _job_relevant(job: str, low_text: str) -> bool:
    tokens = [t for t in job.split("_") if t not in STOP_TOKENS and len(t) > 2]
    return any(t.lower() in low_text for t in tokens)


def _partner_relevant(partner: str, text: str) -> bool:
    digits = re.findall(r"\d{6}", partner)
    if digits and any(d in text for d in digits):
        return True
    if partner.startswith(("CUST_", "VEND_")):
        return False
    words = {w.upper() for w in re.findall(r"[A-Za-z]{3,}", text)}
    return any(partner.upper().startswith(w) for w in words)


def _by_source(evidence: list[Record], source: str) -> list[Record]:
    return [r for r in evidence if r["source"] == source]


# --------------------------------------------------------------------------- planning


def plan(ctx: dict[str, Any]) -> dict[str, Any]:
    """Choose the next tool calls. Round 0 works from the ticket; later rounds follow evidence."""
    ticket: dict[str, Any] = ctx["ticket"]
    evidence: list[Record] = ctx["evidence"]
    made = {_key(c) for c in ctx.get("calls_made", [])}
    calls: list[Call] = []

    def add(tool: str, **args: Any) -> None:
        call = {"tool": tool, "args": args}
        if _key(call) not in made and call not in calls:
            calls.append(call)

    if ctx["round"] == 0:
        _initial_calls(ticket, add)
    else:
        _follow_up_calls(ticket, evidence, add)
    return {"reasoning": "rule-based plan", "calls": calls, "done": not calls}


def _initial_calls(ticket: dict[str, Any], add: Any) -> None:
    text = _text(ticket)
    low = text.lower()
    rng = _range(ticket)
    if ticket["system"] != LANDSCAPE_SYSTEM:
        return
    is_idoc = any(w in low for w in IDOC_WORDS) or "bank" in low
    if is_idoc:
        numbers = re.findall(r"\b(\d{6})\b", text)
        add(
            "search_logs",
            query=f"status 51 {numbers[0]}" if numbers else "status 51",
            date_range=rng,
        )
    elif any(w in low for w in JOB_WORDS):
        add("search_logs", query="cancelled", date_range=rng)
    add("get_user_authorizations", user=ticket["reported_by"])

    material = re.search(r"\b([A-Z]{2}-\d{3,4})\b", text)
    plants = re.findall(r"plant (\d{4})", text)
    customer = re.search(r"customer (\d{6})", text)
    vendor = re.search(r"vendor (\d{6})", text)
    if material and plants:
        add("get_master_data", object_type="material", key=material[1], org={"WERKS": plants[0]})
    elif plants:
        add("lookup_config", table="T001K", filters={"BWKEY": plants[0]})
    if customer and not is_idoc:
        org = {}
        vkorg = re.search(r"sales org (\d{4})", text)
        vtweg = re.search(r"channel (\d{2})", text)
        if vkorg and vtweg:
            org = {"VKORG": vkorg[1], "VTWEG": vtweg[1], "SPART": "00"}
        add("get_master_data", object_type="customer", key=customer[1], org=org or None)
    if vendor and not is_idoc:
        add("get_master_data", object_type="vendor", key=vendor[1])
    if customer and material and ("price" in low or "PR00" in text):
        add("lookup_config", table="A305", filters={"KUNNR": customer[1], "MATNR": material[1]})
    tax = re.search(r"tax code (\w\d)", text)
    if tax:
        add("lookup_config", table="T007A", filters={"KALSM": "TAXINN", "MWSKZ": tax[1]})
    cc = re.search(r"company code (\d{4})", text)
    if "number range" in low and cc:
        add("lookup_config", table="NRIV", filters={"OBJECT": "RF_BELEG", "SUBOBJECT": cc[1]})
    if "account determination" in low:
        add("search_logs", query="account determination", date_range=rng)


def _follow_up_calls(ticket: dict[str, Any], evidence: list[Record], add: Any) -> None:
    text = _text(ticket)
    low = text.lower()
    for r in evidence:
        t = r["text"]
        if r["source"] in ("SM21", "SM37") and "cancelled" in t.lower():
            job = re.search(r"\b(Z[A-Z0-9_]+|F110-[\d-]+)\b", t)
            if job and _job_relevant(job[1], low):
                add("get_job_log", job_name=job[1], date=r["data"]["date"])
        if m := re.search(r"Variant (\S+) does not exist for program (\S+)", t):
            add("lookup_config", table="VARID", filters={"REPORT": m[2], "VARIANT": m[1]})
            add("lookup_config", table="CDHDR", filters={"TABNAME": "VARID"})
        if r["source"] == "SM37" and (m := re.search(r"user (\w+) (?:is locked|for step)", t)):
            add("get_user_authorizations", user=m[1])
            add("lookup_config", table="CDHDR", filters={"TABKEY": f"BNAME={m[1]}"})
        if m := re.search(r"Logon of step user (\w+)", t):
            add("get_user_authorizations", user=m[1])
            add("lookup_config", table="CDHDR", filters={"TABKEY": f"BNAME={m[1]}"})
        if "SPO_NUM" in t:
            add("lookup_config", table="NRIV", filters={"OBJECT": "SPO_NUM"})
        if r["source"] == "EDIDS" and _partner_relevant(_idoc_partner(r, evidence), text):
            if " status 51" in t:
                add("get_idoc_status", idoc_number=r["data"]["DOCNUM"])
            _idoc_follow_ups(t, add)
        if m := re.search(r"Account determination for entry (\w+) (\w+) (\w+) (\w+)", t):
            add(
                "lookup_config",
                table="T030",
                filters={
                    "KTOPL": m[1],
                    "KTOSL": m[2],
                    "BWMOD": "0001",
                    "KOMOK": m[3],
                    "BKLAS": m[4],
                },
            )
            add("lookup_config", table="CDHDR", filters={"TABNAME": "T030"})
        if r["id"].endswith("#absent") and r["source"] in ("T001K", "T007A"):
            add("lookup_config", table="E070", filters={"OBJECTS": f"{r['source']}/*"})
        if r["source"] == "E070":
            _transport_follow_ups(r, evidence, add)
        if r["source"] == "A305":
            add("lookup_config", table="CDHDR", filters={"TABNAME": "A305"})
        if r["source"] in ("LFA1", "LFB1") and (r["data"].get("SPERM") or r["data"].get("ZAHLS")):
            add("lookup_config", table="CDHDR", filters={"TABNAME": r["source"]})
            add("search_logs", query=f"Vendor {r['data']['LIFNR']}", date_range=_range(ticket))
    _number_range_gaps(ticket, evidence, add)


def _idoc_partner(status: Record, evidence: list[Record]) -> str:
    """Sending partner of an EDIDS record, from its text or from the IDoc's control record."""
    m = re.search(r"partner (\S+)", status["text"])
    if m:
        return m[1]
    control = next(
        (
            r
            for r in _by_source(evidence, "EDIDC")
            if r["data"]["DOCNUM"] == status["data"]["DOCNUM"]
        ),
        None,
    )
    return str(control["data"]["SNDPRN"]) if control else ""


def _idoc_follow_ups(t: str, add: Any) -> None:
    if m := re.search(
        r"Partner profile inbound not available \(partner (\S+), type (\w+), message (\w+)\)", t
    ):
        add(
            "lookup_config", table="EDP21", filters={"SNDPRN": m[1], "SNDPRT": m[2], "MESTYP": m[3]}
        )
        add("lookup_config", table="EDP21", filters={"MESTYP": m[3]})
    if m := re.search(r"Partner (\S+) \(type (\w+)\) is not active", t):
        add("lookup_config", table="EDPP1", filters={"PARNUM": m[1], "PARTYP": m[2]})
        add("lookup_config", table="CDHDR", filters={"TABNAME": "EDPP1"})
    if m := re.search(r"Basic type (\S+) is not assigned to message type (\w+)", t):
        add("lookup_config", table="EDIMSG", filters={"MESTYP": m[2], "IDOCTYP": m[1]})
    if "process code" in t:
        partner = re.search(r"partner (\S+)", t)
        if partner:
            add("lookup_config", table="EDP21", filters={"SNDPRN": partner[1]})
        add("lookup_config", table="CDHDR", filters={"TABNAME": "EDP21"})


def _transport_follow_ups(transport: Record, evidence: list[Record], add: Any) -> None:
    """If a transport creates a row we only looked up by a partial key, look it up by its full key."""
    for absent in (r for r in evidence if r["id"].endswith("#absent")):
        table, key = parse_object_key(_object_of(absent["id"]))
        for obj in transport["data"].get("OBJECTS", []):
            t_table, t_key = parse_object_key(obj)
            if t_table == table and t_key != key and key.items() <= t_key.items():
                add("lookup_config", table=table, filters=t_key)


def _number_range_gaps(ticket: dict[str, Any], evidence: list[Record], add: Any) -> None:
    """For a posting-year number range problem, look up intervals missing in that year."""
    year = re.search(r"\d{2}\.\d{2}\.(\d{4})", _text(ticket))
    rows = [r["data"] for r in _by_source(evidence, "NRIV") if not r["data"].get("absent")]
    if not year or not rows:
        return
    have = {(r["OBJECT"], r["SUBOBJECT"], r["NRRANGENR"]) for r in rows if r["TOYEAR"] == year[1]}
    for r in rows:
        k = (r["OBJECT"], r["SUBOBJECT"], r["NRRANGENR"])
        if r["TOYEAR"] != year[1] and k not in have:
            add(
                "lookup_config",
                table="NRIV",
                filters={"OBJECT": k[0], "SUBOBJECT": k[1], "NRRANGENR": k[2], "TOYEAR": year[1]},
            )


# --------------------------------------------------------------------------- diagnosis


def diagnose(ctx: dict[str, Any]) -> dict[str, Any]:
    """Apply the diagnosis rules in order; escalate if none fires."""
    ticket: dict[str, Any] = ctx["ticket"]
    evidence: list[Record] = ctx["evidence"]
    if ticket["system"] != LANDSCAPE_SYSTEM:
        return _escalate(
            ticket,
            evidence,
            f"The ticket is for {ticket['system']}, but only {LANDSCAPE_SYSTEM} can be "
            "inspected. A consultant with access to that system needs to take it.",
        )
    for rule in (_rule_auth, _rule_job, _rule_idoc, _rule_config, _rule_master_data):
        result = rule(ticket, evidence)
        if result is not None:
            return result
    return _escalate(
        ticket,
        evidence,
        "None of the logs, dumps, IDocs, authorization checks or config lookups "
        "explain the symptom. It needs a consultant with access to performance data "
        "or the program code.",
    )


MAX_CANDIDATES = 3
RULES = ("auth", "job", "idoc", "config", "master_data")


def candidates(ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """The rules as a candidate generator (HYBRID=on): up to 3 distinct diagnoses.

    Every rule runs (not only the first that fires), on the evidence the tools returned;
    nothing here sees labels. Each candidate has a category, the object, the evidence IDs
    it cites, a proposed change set and a short rationale. A ticket for another system
    gets no candidates. The model confirms or rejects each one; the answer it gives still
    goes through every validation check.
    """
    ticket: dict[str, Any] = ctx["ticket"]
    evidence: list[Record] = ctx["evidence"]
    if ticket["system"] != LANDSCAPE_SYSTEM:
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    rules = (_rule_auth, _rule_job, _rule_idoc, _rule_config, _rule_master_data)
    for name, rule in zip(RULES, rules, strict=True):
        answer = rule(ticket, evidence)
        if answer is None or not answer.get("root_cause_object"):
            continue
        obj = str(answer["root_cause_object"])
        if obj in seen:
            continue
        seen.add(obj)
        fix_ = answer.get("proposed_fix") or {}
        out.append(
            {
                "rule": name,
                "category": answer["root_cause_category"],
                "object": obj,
                "cited": [e["id"] for e in answer["evidence"]],
                "fix_type": fix_.get("type", ""),
                "change_set": fix_.get("change_set", []),
                "rationale": answer["root_cause"],
            }
        )
        if len(out) == MAX_CANDIDATES:
            break
    return out


def fix(ctx: dict[str, Any]) -> dict[str, Any]:
    """The fix call: the change set the rules would propose for the same evidence.

    ``ctx`` holds the ticket and the evidence (as for ``diagnose``) plus the
    validated draft. Returns ``{"suggestion", "type", "description", "change_set"}``.
    """
    answer = diagnose(ctx)
    proposed = answer.get("proposed_fix") or {}
    return {
        "suggestion": None,
        "type": proposed.get("type", ""),
        "description": proposed.get("description", ""),
        "change_set": proposed.get("change_set", []),
    }


def _answer(
    ticket: dict[str, Any],
    category: str,
    obj: str,
    sentences: list[tuple[str, list[str]]],
    fix: dict[str, Any],
    confidence: float,
) -> dict[str, Any]:
    root_cause = " ".join(
        f"{s.rstrip('.')} " + " ".join(f"[{i}]" for i in ids) + "." for s, ids in sentences
    )
    cited = list(dict.fromkeys(i for _, ids in sentences for i in ids))
    return {
        "ticket_id": ticket["id"],
        "root_cause": root_cause,
        "root_cause_category": category,
        "root_cause_object": obj,
        "evidence": [{"id": i, "why": "supports the root cause"} for i in cited],
        "proposed_fix": fix,
        "confidence": confidence,
        "escalate": False,
        "escalation_reason": None,
    }


def _escalate(ticket: dict[str, Any], evidence: list[Record], reason: str) -> dict[str, Any]:
    return {
        "ticket_id": ticket["id"],
        "root_cause": "The collected evidence does not show the cause of this ticket.",
        "root_cause_category": "unknown",
        "root_cause_object": None,
        "evidence": [],
        "proposed_fix": None,
        "confidence": 0.2,
        "escalate": True,
        "escalation_reason": reason,
    }


def _rule_auth(ticket: dict[str, Any], evidence: list[Record]) -> dict[str, Any] | None:
    created = ticket["created_at"][:19]
    checks = [
        r
        for r in _by_source(evidence, "SU53")
        if r["data"]["user"] == ticket["reported_by"]
        and r["data"]["timestamp"] <= created
        and _created(ticket) - date.fromisoformat(r["data"]["timestamp"][:10]) <= timedelta(days=3)
    ]
    low = _text(ticket).lower()
    checks = [r for r in checks if r["data"]["tcode"].lower() in low or "authoriz" in low]
    if not checks:
        return None
    su53 = checks[-1]
    obj = su53["data"]["object"]
    values = [r for r in _by_source(evidence, "AGR_1251") if r["data"]["OBJECT"] == obj]
    for field, wanted in su53["data"]["checked"].items():
        if field == "ACTVT":
            continue
        rows = [r for r in values if r["data"]["FIELD"] == field]
        if any(wanted in r["data"]["VALUES"] or "*" in r["data"]["VALUES"] for r in rows):
            # Granted by a role (possibly display-only); prefer a role that isn't wildcarded.
            rows = [
                r
                for r in rows
                if "*" not in r["data"]["VALUES"] and wanted not in r["data"]["VALUES"]
            ]
            if not rows:
                continue
        if not rows:
            continue
        target = rows[0]
        role = target["data"]["AGR_NAME"]
        return _answer(
            ticket,
            "auth",
            _object_of(target["id"]),
            [
                (
                    f"The last failed authorization check for {ticket['reported_by']} was object {obj} "
                    f"with {field}={wanted}.",
                    [su53["id"]],
                ),
                (
                    f"Role {role} grants {obj} {field} only for {', '.join(target['data']['VALUES'])}.",
                    [target["id"]],
                ),
            ],
            {
                "type": "add_auth_value",
                "description": f"Add {field}={wanted} to {obj} in role {role}.",
                "change_set": [
                    {
                        "op": "add_auth_value",
                        "role": role,
                        "object": obj,
                        "field": field,
                        "value": wanted,
                    }
                ],
            },
            0.82,
        )
    return None


def _change_log(evidence: list[Record], table: str, tabkey: str | None = None) -> list[Record]:
    return [
        r
        for r in _by_source(evidence, "CDHDR")
        if r["data"]["TABNAME"] == table and (tabkey is None or r["data"]["TABKEY"] == tabkey)
    ]


def _rule_job(ticket: dict[str, Any], evidence: list[Record]) -> dict[str, Any] | None:
    low = _text(ticket).lower()
    for line in _by_source(evidence, "SM37"):
        if not _job_relevant(line["data"]["job"], low):
            continue
        t = line["text"]
        if m := re.search(r"Variant (\S+) does not exist for program (\S+)", t):
            absent = [r for r in _by_source(evidence, "VARID") if r["id"].endswith("#absent")]
            deleted = _change_log(evidence, "VARID", f"REPORT={m[2]},VARIANT={m[1]}")
            if absent and deleted and isinstance(deleted[0]["data"]["VALUE_OLD"], dict):
                old = deleted[0]["data"]["VALUE_OLD"]
                return _answer(
                    ticket,
                    "job",
                    f"VARID/REPORT={m[2]},VARIANT={m[1]}",
                    [
                        (
                            f"Job {line['data']['job']} was cancelled because variant {m[1]} of {m[2]} "
                            "does not exist.",
                            [line["id"], absent[0]["id"]],
                        ),
                        (
                            f"The variant was deleted on {deleted[0]['data']['UDATE']}.",
                            [deleted[0]["id"]],
                        ),
                    ],
                    {
                        "type": "insert_row",
                        "description": f"Recreate variant {m[1]} with the values it had before deletion.",
                        "change_set": [
                            {
                                "op": "insert_row",
                                "table": "VARID",
                                "key": {"REPORT": m[2], "VARIANT": m[1]},
                                "values": old,
                            }
                        ],
                    },
                    0.88,
                )
        if m := re.search(r"user (\w+) is locked", t):
            user = _row(evidence, "USR02", "BNAME", m[1])
            if user and user["data"]["UFLAG"] != "0":
                why = _change_log(evidence, "USR02", f"BNAME={m[1]}")
                return _answer(
                    ticket,
                    "job",
                    f"USR02/BNAME={m[1]}",
                    [
                        (
                            f"Job {line['data']['job']} could not start because step user {m[1]} is locked.",
                            [line["id"]],
                        ),
                        (
                            f"USR02 shows lock flag {user['data']['UFLAG']} for {m[1]}.",
                            [user["id"], *[w["id"] for w in why[:1]]],
                        ),
                    ],
                    {
                        "type": "update_row",
                        "description": f"Unlock technical user {m[1]}.",
                        "change_set": [
                            {
                                "op": "update_row",
                                "table": "USR02",
                                "key": {"BNAME": m[1]},
                                "field": "UFLAG",
                                "old": user["data"]["UFLAG"],
                                "new": "0",
                            }
                        ],
                    },
                    0.8,
                )
        if m := re.search(r"Logon of step user (\w+) for step (\d+)", t):
            user = _row(evidence, "USR02", "BNAME", m[1])
            if user and user["data"]["GLTGB"] < line["data"]["date"].replace("-", ""):
                step = [
                    r
                    for r in _by_source(evidence, "TBTCP")
                    if r["data"]["JOBNAME"] == line["data"]["job"]
                ]
                replacement = _technical_user_sharing_role(evidence, m[1])
                if step and replacement:
                    return _answer(
                        ticket,
                        "job",
                        f"USR02/BNAME={m[1]}",
                        [
                            (
                                f"Job {line['data']['job']} failed because step user {m[1]} could not log on.",
                                [line["id"], step[0]["id"]],
                            ),
                            (
                                f"User {m[1]} has been invalid since {user['data']['GLTGB']}.",
                                [user["id"]],
                            ),
                        ],
                        {
                            "type": "update_row",
                            "description": f"Run the step as technical user {replacement} instead of {m[1]}.",
                            "change_set": [
                                {
                                    "op": "update_row",
                                    "table": "TBTCP",
                                    "key": {
                                        "JOBNAME": line["data"]["job"],
                                        "STEPCOUNT": str(int(m[2])),
                                    },
                                    "field": "AUTHCKNAM",
                                    "old": m[1],
                                    "new": replacement,
                                }
                            ],
                        },
                        0.74,
                    )
        if "SPO_NUM" in t:
            full = [
                r
                for r in _by_source(evidence, "NRIV")
                if r["data"].get("OBJECT") == "SPO_NUM"
                and r["data"]["NRLEVEL"] == r["data"]["TONUMBER"]
            ]
            if full:
                row = full[0]["data"]
                return _answer(
                    ticket,
                    "job",
                    _object_of(full[0]["id"]),
                    [
                        (
                            f"Job {line['data']['job']} was cancelled because no spool number was free.",
                            [line["id"]],
                        ),
                        (
                            f"Spool number range SPO_NUM is at its limit {row['TONUMBER']}.",
                            [full[0]["id"]],
                        ),
                    ],
                    {
                        "type": "update_row",
                        "description": "Raise the upper limit of spool number range SPO_NUM to 999999.",
                        "change_set": [
                            {
                                "op": "update_row",
                                "table": "NRIV",
                                "key": {
                                    "OBJECT": "SPO_NUM",
                                    "SUBOBJECT": row["SUBOBJECT"],
                                    "NRRANGENR": row["NRRANGENR"],
                                    "TOYEAR": row["TOYEAR"],
                                },
                                "field": "TONUMBER",
                                "old": row["TONUMBER"],
                                "new": "999999",
                            }
                        ],
                    },
                    0.72,
                )
    return None


def _row(evidence: list[Record], source: str, field: str, value: str) -> Record | None:
    for r in _by_source(evidence, source):
        if not r["data"].get("absent") and r["data"].get(field) == value:
            return r
    return None


def _technical_user_sharing_role(evidence: list[Record], user: str) -> str | None:
    roles = {
        r["data"]["AGR_NAME"]
        for r in _by_source(evidence, "AGR_USERS")
        if r["data"]["UNAME"] == user
    }
    for r in _by_source(evidence, "AGR_USERS"):
        if r["data"]["AGR_NAME"] in roles and r["data"]["UNAME"].startswith("BATCH_"):
            return str(r["data"]["UNAME"])
    # Fall back to the naming convention BATCH_<module> from the role name Z_<module>_...
    for role in sorted(roles):
        parts = role.split("_")
        if len(parts) > 1:
            return f"BATCH_{parts[1]}"
    return None


def _rule_idoc(ticket: dict[str, Any], evidence: list[Record]) -> dict[str, Any] | None:
    text = _text(ticket)
    for s in _by_source(evidence, "EDIDS"):
        control = next(
            (
                r
                for r in _by_source(evidence, "EDIDC")
                if r["data"]["DOCNUM"] == s["data"]["DOCNUM"]
            ),
            None,
        )
        if s["data"]["STATUS"] != "51" or not _partner_relevant(_idoc_partner(s, evidence), text):
            continue
        t = s["text"]
        if m := re.search(
            r"Partner profile inbound not available \(partner (\S+), type (\w+), message (\w+)\)", t
        ):
            absent = [r for r in _by_source(evidence, "EDP21") if r["id"].endswith("#absent")]
            sibling = next(
                (
                    r
                    for r in _by_source(evidence, "EDP21")
                    if not r["data"].get("absent") and r["data"]["MESTYP"] == m[3]
                ),
                None,
            )
            if absent:
                values = (
                    {k: sibling["data"][k] for k in ("SNDPFC", "EVCODE", "INMOD")}
                    if sibling
                    else {}
                )
                return _answer(
                    ticket,
                    "interface",
                    _object_of(absent[0]["id"]),
                    [
                        (
                            f"Inbound {m[3]} IDocs from {m[1]} fail with status 51 because there is no "
                            "inbound partner profile.",
                            [s["id"], absent[0]["id"]],
                        ),
                    ]
                    + (
                        [
                            (
                                f"Other {m[3]} partners use process code {values['EVCODE']}.",
                                [sibling["id"]],
                            )
                        ]
                        if sibling
                        else []
                    ),
                    {
                        "type": "insert_row",
                        "description": f"Create the inbound partner profile for {m[1]} / {m[3]}.",
                        "change_set": [
                            {
                                "op": "insert_row",
                                "table": "EDP21",
                                "key": {"SNDPRN": m[1], "SNDPRT": m[2], "MESTYP": m[3]},
                                "values": values,
                            }
                        ],
                    },
                    0.84 if sibling else 0.6,
                )
        if m := re.search(r"Partner (\S+) \(type (\w+)\) is not active", t):
            row = _row(evidence, "EDPP1", "PARNUM", m[1])
            if row and row["data"]["STATUS"] != "A":
                why = _change_log(evidence, "EDPP1", f"PARNUM={m[1]},PARTYP={m[2]}")
                return _answer(
                    ticket,
                    "interface",
                    _object_of(row["id"]),
                    [
                        (f"IDocs from {m[1]} fail because the partner is not active.", [s["id"]]),
                        (
                            f"EDPP1 shows status {row['data']['STATUS']}.",
                            [row["id"], *[w["id"] for w in why[:1]]],
                        ),
                    ],
                    {
                        "type": "update_row",
                        "description": f"Set partner {m[1]} back to active.",
                        "change_set": [
                            {
                                "op": "update_row",
                                "table": "EDPP1",
                                "key": {"PARNUM": m[1], "PARTYP": m[2]},
                                "field": "STATUS",
                                "old": row["data"]["STATUS"],
                                "new": "A",
                            }
                        ],
                    },
                    0.8,
                )
        if m := re.search(r"Basic type (\S+) is not assigned to message type (\w+)", t):
            absent = [r for r in _by_source(evidence, "EDIMSG") if r["id"].endswith("#absent")]
            if absent:
                return _answer(
                    ticket,
                    "interface",
                    _object_of(absent[0]["id"]),
                    [
                        (
                            f"{m[2]} IDocs arrive as basic type {m[1]}, which is not assigned to {m[2]}.",
                            [s["id"], absent[0]["id"]],
                        ),
                    ],
                    {
                        "type": "insert_row",
                        "description": f"Assign basic type {m[1]} to message type {m[2]} (WE82).",
                        "change_set": [
                            {
                                "op": "insert_row",
                                "table": "EDIMSG",
                                "key": {"MESTYP": m[2], "IDOCTYP": m[1]},
                                "values": {"RELEASED": "740"},
                            }
                        ],
                    },
                    0.78,
                )
        if "process code" in t and control:
            p = control["data"]
            key = f"MESTYP={p['MESTYP']},SNDPRN={p['SNDPRN']},SNDPRT={p['SNDPRT']}"
            change = _change_log(evidence, "EDP21", key)
            profile = next(
                (r for r in _by_source(evidence, "EDP21") if _object_of(r["id"]) == f"EDP21/{key}"),
                None,
            )
            if change and profile:
                c = change[0]["data"]
                return _answer(
                    ticket,
                    "interface",
                    f"EDP21/{key}",
                    [
                        (
                            f"Invoices from {p['SNDPRN']} fail because the profile now uses process code "
                            f"{c['VALUE_NEW']}, which expects a PO reference.",
                            [s["id"], profile["id"]],
                        ),
                        (
                            f"The process code was changed from {c['VALUE_OLD']} on {c['UDATE']}.",
                            [change[0]["id"]],
                        ),
                    ],
                    {
                        "type": "update_row",
                        "description": f"Restore process code {c['VALUE_OLD']} on the inbound profile.",
                        "change_set": [
                            {
                                "op": "update_row",
                                "table": "EDP21",
                                "key": {
                                    "SNDPRN": p["SNDPRN"],
                                    "SNDPRT": p["SNDPRT"],
                                    "MESTYP": p["MESTYP"],
                                },
                                "field": "EVCODE",
                                "old": c["VALUE_NEW"],
                                "new": c["VALUE_OLD"],
                            }
                        ],
                    },
                    0.8,
                )
    return None


def _rule_config(ticket: dict[str, Any], evidence: list[Record]) -> dict[str, Any] | None:
    for r in evidence:
        if not r["id"].endswith("#absent"):
            continue
        obj = _object_of(r["id"])
        table, key = parse_object_key(obj)
        if table == "NRIV":
            sibling = next(
                (
                    x
                    for x in _by_source(evidence, "NRIV")
                    if not x["data"].get("absent")
                    and x["data"]["NRRANGENR"] == key.get("NRRANGENR")
                    and x["data"]["SUBOBJECT"] == key.get("SUBOBJECT")
                ),
                None,
            )
            if sibling and len(key) == 4:
                d = sibling["data"]
                return _answer(
                    ticket,
                    "config",
                    obj,
                    [
                        (
                            f"Number range {key['NRRANGENR']} of {key['OBJECT']} has no interval for "
                            f"{key['TOYEAR']} in company code {key['SUBOBJECT']}.",
                            [r["id"]],
                        ),
                        (f"The interval exists for {d['TOYEAR']}.", [sibling["id"]]),
                    ],
                    {
                        "type": "insert_row",
                        "description": f"Create the {key['TOYEAR']} interval like the {d['TOYEAR']} one.",
                        "change_set": [
                            {
                                "op": "insert_row",
                                "table": "NRIV",
                                "key": key,
                                "values": {
                                    "FROMNUMBER": d["FROMNUMBER"],
                                    "TONUMBER": d["TONUMBER"],
                                    "NRLEVEL": "0",
                                },
                            }
                        ],
                    },
                    0.78,
                )
        if table in ("T001K", "T007A"):
            transport = next(
                (x for x in _by_source(evidence, "E070") if obj in x["data"].get("OBJECTS", [])),
                None,
            )
            if transport and not transport["data"]["IMPORTED_PRD"]:
                values = _values_from_transport(table, transport["data"]["AS4TEXT"])
                if values:
                    return _answer(
                        ticket,
                        "config",
                        obj,
                        [
                            (f"{obj} does not exist in {LANDSCAPE_SYSTEM}.", [r["id"]]),
                            (
                                f"Transport {transport['data']['TRKORR']} creates it but was never imported "
                                "into production.",
                                [transport["id"]],
                            ),
                        ],
                        {
                            "type": "insert_row",
                            "description": f"Create {obj} as in transport {transport['data']['TRKORR']} "
                            "(or import the transport).",
                            "change_set": [
                                {"op": "insert_row", "table": table, "key": key, "values": values}
                            ],
                        },
                        0.76,
                    )
        if table == "T030":
            deleted = _change_log(evidence, "T030", ",".join(f"{k}={key[k]}" for k in sorted(key)))
            dump = next(
                (x for x in _by_source(evidence, "ST22") if "Account determination" in x["text"]),
                None,
            )
            if deleted and dump and isinstance(deleted[0]["data"]["VALUE_OLD"], dict):
                return _answer(
                    ticket,
                    "config",
                    obj,
                    [
                        (
                            "Goods issues dump because account determination has no entry for this key.",
                            [dump["id"], r["id"]],
                        ),
                        (
                            f"The entry was deleted by a transport on {deleted[0]['data']['UDATE']}.",
                            [deleted[0]["id"]],
                        ),
                    ],
                    {
                        "type": "insert_row",
                        "description": "Restore the deleted account determination entry.",
                        "change_set": [
                            {
                                "op": "insert_row",
                                "table": "T030",
                                "key": key,
                                "values": deleted[0]["data"]["VALUE_OLD"],
                            }
                        ],
                    },
                    0.85,
                )
    return _rule_pricing(ticket, evidence)


def _values_from_transport(table: str, text: str) -> dict[str, str] | None:
    if table == "T001K":
        m = re.search(r"company code (\d{4})", text)
        return {"BUKRS": m[1], "BWMOD": "0001"} if m else None
    m = re.search(r"\((\d+%)\)", text)
    return {"TEXT1": f"GST {m[1]}"} if m else None


def _rule_pricing(ticket: dict[str, Any], evidence: list[Record]) -> dict[str, Any] | None:
    rows = sorted(
        (r for r in _by_source(evidence, "A305") if not r["data"].get("absent")),
        key=lambda r: (r["data"]["KSCHL"], r["data"]["DATAB"]),
    )
    day = _created(ticket).strftime("%Y%m%d")
    for prev, nxt in itertools.pairwise(rows):
        p, n = prev["data"], nxt["data"]
        if p["KSCHL"] != n["KSCHL"] or not (p["DATBI"] < day < n["DATAB"]):
            continue
        fixed = date(int(p["DATBI"][:4]), int(p["DATBI"][4:6]), int(p["DATBI"][6:])) + timedelta(
            days=1
        )
        new = fixed.strftime("%Y%m%d")
        if new[4:] == n["DATAB"][4:]:
            return _answer(
                ticket,
                "config",
                _object_of(nxt["id"]),
                [
                    (f"The previous {p['KSCHL']} record ended on {p['DATBI']}.", [prev["id"]]),
                    (
                        f"The follow-up record starts on {n['DATAB']} instead of {new}, so there is no "
                        "valid price in between.",
                        [nxt["id"]],
                    ),
                ],
                {
                    "type": "update_row",
                    "description": f"Correct the start date of the new price record to {new}.",
                    "change_set": [
                        {
                            "op": "update_row",
                            "table": "A305",
                            "key": {"KNUMH": n["KNUMH"]},
                            "field": "DATAB",
                            "old": n["DATAB"],
                            "new": new,
                        }
                    ],
                },
                0.7,
            )
    return None


def _rule_master_data(ticket: dict[str, Any], evidence: list[Record]) -> dict[str, Any] | None:
    for r in evidence:
        if r["id"].endswith("#absent") and r["source"] in ("MARC", "KNVV"):
            obj = _object_of(r["id"])
            table, key = parse_object_key(obj)
            main = "MATNR" if table == "MARC" else "KUNNR"
            sibling = next(
                (
                    x
                    for x in _by_source(evidence, table)
                    if not x["data"].get("absent") and x["data"][main] == key[main]
                ),
                None,
            )
            if sibling:
                values = {k: v for k, v in sibling["data"].items() if k not in key}
                return _answer(
                    ticket,
                    "master_data",
                    obj,
                    [
                        (f"{obj} does not exist.", [r["id"]]),
                        (
                            "The same object is maintained at another org level and can be used as a template.",
                            [sibling["id"]],
                        ),
                    ],
                    {
                        "type": "insert_row",
                        "description": f"Extend {key[main]} to the missing org level, copying {_object_of(sibling['id'])}.",
                        "change_set": [
                            {"op": "insert_row", "table": table, "key": key, "values": values}
                        ],
                    },
                    0.74,
                )
    text = _text(ticket)
    for r in _by_source(evidence, "LFB1") + _by_source(evidence, "LFA1"):
        d = r["data"]
        if d.get("absent") or d["LIFNR"] not in text:
            continue
        field = "ZAHLS" if r["source"] == "LFB1" else "SPERM"
        if d.get(field):
            key = {k: d[k] for k in (("LIFNR", "BUKRS") if field == "ZAHLS" else ("LIFNR",))}
            what = "payment block" if field == "ZAHLS" else "purchasing block"
            return _answer(
                ticket,
                "master_data",
                _object_of(r["id"]),
                [
                    (f"Vendor {d['LIFNR']} has a {what} ({field}={d[field]}).", [r["id"]]),
                ],
                {
                    "type": "update_row",
                    "description": f"Remove the {what} after confirming with the vendor master team.",
                    "change_set": [
                        {
                            "op": "update_row",
                            "table": r["source"],
                            "key": key,
                            "field": field,
                            "old": d[field],
                            "new": "",
                        }
                    ],
                },
                0.66,
            )
    return None
