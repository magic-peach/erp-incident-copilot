"""FastAPI app: ticket queue, investigation, approval, apply/rollback and the audit log."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse

from app import intake
from app.agent.investigator import Investigator, agent_limits
from app.agent.providers import Provider, ProviderError, make_provider
from app.agent.tools import ToolBox
from app.auditor import Auditor, Finding
from app.config import Settings, load_settings
from app.deps import BlastRadius, DependencyMap, Rules, blast_radius
from app.fixes.applier import Applier, ApplyError
from app.fixes.planner import ChangeSetError, plan_change_set
from app.landscape import parse_object_key, reset_runtime_copy
from app.memory import FixMemory, entries_from_library
from app.models import (
    DecisionRequest,
    Investigation,
    ProposedFix,
    RollbackRequest,
    Ticket,
    ToolResult,
)
from app.outcomes import summarize, to_csv
from app.store import Store

ProviderFactory = Callable[[Settings], Provider]


def load_tickets(folder: Path) -> dict[str, Ticket]:
    """All tickets in ``folder``, keyed by ID."""
    tickets = (Ticket.model_validate_json(p.read_text()) for p in sorted(folder.glob("*.json")))
    return {t.id: t for t in tickets}


def create_app(
    settings: Settings | None = None, provider_factory: ProviderFactory = make_provider
) -> FastAPI:
    """Build the API. Tests pass their own settings and provider factory."""
    settings = settings or load_settings()
    if not settings.landscape_runtime.exists():
        reset_runtime_copy(settings.landscape_source, settings.landscape_runtime)
    store = Store(settings.db_path)
    tickets = load_tickets(settings.tickets_dir)
    sources = dict.fromkeys(tickets, "console")
    for t, source in store.runtime_tickets():
        tickets[t.id], sources[t.id] = t, source

    def add_ticket(make: Any, source: str, origin: str, **detail: Any) -> tuple[Ticket, bool]:
        """Create (or find) a runtime ticket and log where it came from. True if new."""
        known = len(tickets)
        t = store.add_ticket(make, source, origin)
        tickets[t.id], sources[t.id] = t, source
        created = len(tickets) > known
        if created:
            store.audit("system", "ticket.created", ticket_id=t.id, source=source, **detail)
        return t, created

    tools = ToolBox(settings.landscape_runtime, hints=settings.features.tool_hints)
    applier = Applier(settings.landscape_runtime, protected_root=settings.landscape_source)

    app = FastAPI(
        title="ERP Incident Copilot",
        version="0.1.0",
        description="Demo agent for SAP-style tickets. All data is synthetic.",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def get_ticket(ticket_id: str) -> Ticket:
        if ticket_id not in tickets:
            raise HTTPException(404, f"ticket {ticket_id} not found")
        return tickets[ticket_id]

    def get_proposal(proposal_id: int) -> dict[str, Any]:
        proposal = store.get_proposal(proposal_id)
        if proposal is None:
            raise HTTPException(404, f"proposal {proposal_id} not found")
        return proposal

    risk_rules = Rules.load()

    def memory() -> FixMemory | None:
        if not settings.features.memory:
            return None
        text = {t.id: f"{t.title} {t.description}" for t in tickets.values()}
        return FixMemory(entries_from_library(store.fix_library(), text))

    def radius_of(proposal: dict[str, Any]) -> BlastRadius | None:
        """The blast radius of a proposal's fix against the runtime landscape as it is now."""
        fix = proposal["investigation"]["diagnosis"].get("proposed_fix")
        if not fix:
            return None
        change_set = ProposedFix.model_validate(fix).change_set
        return blast_radius(
            change_set,
            tools.ls,
            DependencyMap.load(settings.landscape_runtime),
            risk_rules,
            ticket_id=proposal["ticket_id"],
        )

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "provider": settings.llm_provider,
            "features": {
                "memory": settings.features.memory,
                "blast_radius": settings.blast_radius,
                "auditor": settings.auditor,
                "intake": settings.intake,
            },
        }

    @app.get("/tickets")
    def list_tickets() -> list[dict[str, Any]]:
        latest = store.latest_proposals()
        return [
            {**t.model_dump(), "source": sources[t.id], "proposal": latest.get(t.id)}
            for t in tickets.values()
        ]

    @app.get("/tickets/{ticket_id}")
    def ticket_detail(ticket_id: str) -> dict[str, Any]:
        ticket = get_ticket(ticket_id)
        return {
            **ticket.model_dump(),
            "source": sources[ticket_id],
            "proposal_ids": store.proposal_ids_for(ticket_id),
        }

    @app.post("/tickets/{ticket_id}/investigate")
    async def investigate(ticket_id: str) -> dict[str, Any]:
        ticket = get_ticket(ticket_id)
        store.audit(
            "agent",
            "investigate.start",
            ticket_id=ticket_id,
            provider=settings.llm_provider,
            source=sources[ticket_id],
        )

        def on_tool_call(result: ToolResult) -> None:
            store.audit(
                "agent",
                "tool_call",
                ticket_id=ticket_id,
                tool=result.tool,
                args=result.args,
                records=[r.id for r in result.records],
                note=result.note,
            )

        try:
            async with provider_factory(settings) as provider:
                inv = await Investigator(
                    tools,
                    provider,
                    limits=agent_limits(settings),
                    on_tool_call=on_tool_call,
                    memory=memory(),
                ).investigate(ticket)
        except ProviderError as exc:
            store.audit("agent", "investigate.failed", ticket_id=ticket_id, error=str(exc))
            raise HTTPException(503, f"model provider unavailable: {exc}") from exc

        plan: dict[str, Any] | None = None
        plan_error: str | None = None
        fix = inv.diagnosis.proposed_fix
        if fix is not None and not inv.diagnosis.escalate:
            try:
                p = plan_change_set(fix.change_set, tools.ls)
                plan = {
                    "diffs": [d.model_dump() for d in p.diffs],
                    "rollback": [op.model_dump() for op in p.rollback],
                }
            except ChangeSetError as exc:
                plan_error = str(exc)
            if plan is not None and settings.blast_radius:
                br = blast_radius(
                    fix.change_set,
                    tools.ls,
                    DependencyMap.load(settings.landscape_runtime),
                    risk_rules,
                    ticket_id=ticket_id,
                )
                plan["blast_radius"] = br.model_dump()
        proposal_id = store.add_proposal(inv, plan, plan_error)
        d = inv.diagnosis
        store.audit(
            "agent",
            "investigate.done",
            ticket_id=ticket_id,
            proposal_id=proposal_id,
            category=d.root_cause_category,
            object=d.root_cause_object,
            confidence=d.confidence,
            escalate=d.escalate,
            source=sources[ticket_id],
            llm_backends=sorted({c.backend for c in inv.llm_calls}),
        )
        return get_proposal(proposal_id)

    @app.get("/proposals/{proposal_id}")
    def proposal_detail(proposal_id: int) -> dict[str, Any]:
        return get_proposal(proposal_id)

    @app.post("/proposals/{proposal_id}/decision")
    def decide(proposal_id: int, body: DecisionRequest) -> dict[str, Any]:
        proposal = get_proposal(proposal_id)
        if proposal["status"] == "escalated":
            raise HTTPException(409, "escalated proposals go to a human consultant, not approval")
        if proposal["status"] != "proposed":
            raise HTTPException(409, f"proposal is already {proposal['status']}")
        ticket_id = proposal["ticket_id"]
        risk = radius_of(proposal) if settings.blast_radius else None
        # A high-risk approval needs the typed phrase and a comment, enforced here and not
        # only in the console.
        if (
            body.decision == "approve"
            and risk is not None
            and risk.level == "high"
            and ((body.confirmation or "").strip() != risk.confirmation or not body.comment.strip())
        ):
            raise HTTPException(
                422,
                f"high-risk change: type {risk.confirmation!r} and give a comment to approve "
                f"({'; '.join(risk.reasons)})",
            )
        store.add_decision(proposal_id, body.decision, body.comment, body.actor)
        store.audit(
            body.actor,
            f"decision.{body.decision}",
            ticket_id=ticket_id,
            proposal_id=proposal_id,
            comment=body.comment,
            **({"risk": risk.level} if risk is not None else {}),
        )
        if body.decision == "reject":
            store.set_status(proposal_id, "rejected")
            return get_proposal(proposal_id)
        store.set_status(proposal_id, "approved")
        try:
            diff = applier.apply_proposal(store, proposal_id, body.actor)
        except ApplyError as exc:
            store.set_status(proposal_id, "apply_failed")
            store.audit(
                "system",
                "apply.failed",
                ticket_id=ticket_id,
                proposal_id=proposal_id,
                error=str(exc),
            )
            raise HTTPException(409, f"approved, but the fix could not be applied: {exc}") from exc
        store.set_status(proposal_id, "applied")
        store.audit("system", "apply", ticket_id=ticket_id, proposal_id=proposal_id, diff=diff)
        inv = Investigation.model_validate(proposal["investigation"])
        store.record_approved_fix(
            proposal_id,
            inv,
            summary=f"{inv.diagnosis.root_cause} Approved by {body.actor}: {body.comment}".strip(),
        )
        return get_proposal(proposal_id)

    @app.post("/proposals/{proposal_id}/rollback")
    def rollback(proposal_id: int, body: RollbackRequest | None = None) -> dict[str, Any]:
        actor = (body or RollbackRequest()).actor
        proposal = get_proposal(proposal_id)
        try:
            diff = applier.rollback_proposal(store, proposal_id)
        except ApplyError as exc:
            raise HTTPException(409, str(exc)) from exc
        store.mark_rolled_back(proposal_id, actor)
        store.set_status(proposal_id, "rolled_back")
        store.audit(
            actor, "rollback", ticket_id=proposal["ticket_id"], proposal_id=proposal_id, diff=diff
        )
        return get_proposal(proposal_id)

    @app.get("/proposals/{proposal_id}/blast-radius")
    def proposal_blast_radius(proposal_id: int) -> dict[str, Any]:
        """Impact and risk of the proposal's fix, computed now (BLAST_RADIUS=on)."""
        if not settings.blast_radius:
            raise HTTPException(404, "blast radius is off (BLAST_RADIUS=on enables it)")
        br = radius_of(get_proposal(proposal_id))
        if br is None:
            raise HTTPException(404, "this proposal has no fix")
        return br.model_dump()

    @app.get("/proposals/{proposal_id}/similar")
    def similar(proposal_id: int) -> list[dict[str, Any]]:
        """Approved fixes from other tickets with the same category and table."""
        d = get_proposal(proposal_id)["investigation"]["diagnosis"]
        mem = memory()
        if mem is not None:
            # MEMORY=on: the same BM25 search the agent used, rolled-back fixes included.
            ticket = get_ticket(get_proposal(proposal_id)["ticket_id"])
            hits = mem.search(f"{ticket.title} {ticket.description}", exclude_ticket=ticket.id)
            return [
                {**e.record().data, "id": e.id, "summary": e.summary, "score": round(s, 3)}
                for e, s in hits
            ]
        obj = d.get("root_cause_object")
        table = parse_object_key(obj)[0] if obj else None
        return store.similar_fixes(
            d["root_cause_category"], table, exclude_ticket=get_proposal(proposal_id)["ticket_id"]
        )

    @app.get("/fixes")
    def fix_library() -> list[dict[str, Any]]:
        """The fix library: every approved fix, newest first, with rolled-back ones marked."""
        out = []
        for e in reversed(entries_from_library(store.fix_library(), {})):
            rec = e.record()
            out.append(
                {
                    **rec.data,
                    "id": rec.id,
                    "ticket_title": tickets[e.ticket_id].title if e.ticket_id in tickets else "",
                    "summary": e.summary,
                }
            )
        return out

    def findings() -> dict[str, Finding]:
        if not settings.auditor:
            raise HTTPException(404, "the config auditor is off (AUDITOR=on enables it)")
        return {f.id: f for f in Auditor(tools.ls).run()}

    @app.get("/auditor/findings")
    def auditor_findings() -> list[dict[str, Any]]:
        """Findings in the runtime landscape now, each with the ticket made from it, if any."""
        made = store.ticket_origins("auditor")
        return [{**f.model_dump(), "ticket_id": made.get(f.id)} for f in findings().values()]

    @app.post("/auditor/findings/{finding_id}/ticket")
    def ticket_from_finding(finding_id: str) -> dict[str, Any]:
        """One click: a ticket from the finding, investigated and approved like any other."""
        f = findings().get(finding_id)
        if f is None:
            raise HTTPException(404, f"no finding {finding_id} in the current landscape")

        def make(tid: str) -> Ticket:
            return Ticket(
                id=tid,
                title=f.title,
                description=(
                    f"{f.detail} Impact: {f.impact} Raised by the config auditor (rule {f.rule}, "
                    f"severity {f.severity}). Finding {f.id} cites {', '.join(f.citations)}."
                ),
                reported_by="config-auditor",
                priority="P1" if f.severity == "high" else "P2",
                system="S4-PRD",
                created_at=datetime.now(UTC).isoformat(timespec="seconds"),
            )

        t, _ = add_ticket(make, "auditor", f.id, finding=f.id, rule=f.rule)
        return {**t.model_dump(), "source": "auditor"}

    # ------------------------------------------------------------------ intake

    def intake_on() -> None:
        if not settings.intake:
            raise HTTPException(404, "intake is off (INTAKE=on enables it)")

    def take_email(raw: bytes) -> dict[str, Any]:
        msg = intake.parse_email(raw)
        if intake.is_own_or_automated(settings, msg):
            store.audit("system", "intake.ignored", message_id=msg.origin, sender=msg.sender)
            return {"ticket": None, "created": False, "reply": None, "ignored": True}
        t, created = add_ticket(
            lambda tid: intake.ticket_from(msg, tid), "email", msg.origin, sender=msg.sender
        )
        reply = None
        if created:
            store.audit("system", "intake.email", ticket_id=t.id, message_id=msg.origin)
            reply = intake.send_email(settings, intake.reply_email(settings, msg, t))
        return {"ticket": t.model_dump(), "created": created, "reply": reply}

    @app.post("/intake/email")
    async def intake_email(request: Request) -> dict[str, Any]:
        """One raw RFC 822 message (e.g. curl --data-binary @mail.eml) becomes a ticket."""
        intake_on()
        raw = await request.body()
        if not raw.strip():
            raise HTTPException(422, "empty message")
        return take_email(raw)

    @app.post("/intake/email/poll")
    def intake_poll() -> list[dict[str, Any]]:
        """Read the inbox folder and/or the local SMTP catcher; one ticket per new message."""
        intake_on()
        raw: list[tuple[str, bytes]] = []
        if settings.intake_inbox is not None:
            raw += intake.inbox_files(settings.intake_inbox, set())
        if settings.mailpit_api:
            try:
                raw += intake.mailpit_messages(settings.mailpit_api, set())
            except httpx.HTTPError as exc:
                raise HTTPException(503, f"mail catcher unavailable: {exc}") from exc
        return [r for _, data in raw if (r := take_email(data))["created"]]

    @app.post("/intake/slack/events")
    async def intake_slack(request: Request) -> dict[str, Any]:
        """Slack Events API: signed requests only; an app mention becomes a ticket."""
        intake_on()
        body = await request.body()
        ok = intake.verify_slack(
            intake.slack_secret(),
            request.headers.get("X-Slack-Request-Timestamp", ""),
            body,
            request.headers.get("X-Slack-Signature", ""),
        )
        if not ok:
            raise HTTPException(401, "bad or missing Slack signature")
        payload = json.loads(body or b"{}")
        if payload.get("type") == "url_verification":
            return {"challenge": payload.get("challenge", "")}
        msg = intake.parse_slack_event(payload)
        if msg is None:
            return {"ok": True, "ignored": True}
        t, created = add_ticket(
            lambda tid: intake.ticket_from(msg, tid), "slack", msg.origin, sender=msg.sender
        )
        blocks = intake.slack_blocks(settings, t)
        posted = None
        if created:
            store.audit("system", "intake.slack", ticket_id=t.id, event_id=msg.origin)
            posted = intake.post_slack(msg, blocks, f"Logged {t.id}: {t.title}")
        return {
            "ok": True,
            "ticket": t.model_dump(),
            "created": created,
            "blocks": blocks,
            "posted": posted,
        }

    @app.get("/outcomes")
    def outcomes() -> dict[str, Any]:
        """The dashboard's numbers, from the audit log; hours saved is a labelled estimate."""
        return summarize(store.all_audit_entries())

    @app.get("/outcomes.csv", response_class=PlainTextResponse)
    def outcomes_csv() -> PlainTextResponse:
        return PlainTextResponse(
            to_csv(store.all_audit_entries()),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="outcomes.csv"'},
        )

    @app.get("/audit")
    def audit(limit: int = 500) -> list[dict[str, Any]]:
        return store.audit_entries(limit)

    return app
