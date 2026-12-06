"""Ticket intake by email and (optionally) Slack (INTAKE=on).

Email: a message becomes a ticket (source ``email``). Inbound mail is read from a folder
of ``.eml`` files (``INTAKE_INBOX``), from a local SMTP catcher's REST API
(``MAILPIT_API``, e.g. Mailpit), or posted raw to ``POST /intake/email``. The reply,
with the ticket ID and a console link, goes through ``SMTP_HOST`` if set, else into
``INTAKE_OUTBOX`` as an ``.eml`` file. No real mailbox is needed.

Slack: ``POST /intake/slack/events`` takes Events API callbacks. Every request must carry
a valid ``X-Slack-Signature`` for ``SLACK_SIGNING_SECRET`` (read from the environment,
never stored or logged) and a timestamp under five minutes old. A mention of the app
becomes a ticket (source ``slack``); the answer carries Block Kit buttons that open the
ticket in the console. With ``SLACK_BOT_TOKEN`` set the answer is posted to the channel;
without it nothing is sent anywhere.

The same message or event never makes two tickets (its id is the ticket's origin).
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import smtplib
import time
from datetime import UTC, datetime
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import parseaddr
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel

from app.config import Settings
from app.landscape import MAIN_SYSTEM
from app.models import Ticket

SIGNATURE_MAX_AGE_S = 300
SYSTEMS = (MAIN_SYSTEM, "PLAN", "WMS")
_PRIORITY = re.compile(r"\[(P[1-4])\]", re.IGNORECASE)
_SYSTEM = re.compile(r"^\s*system\s*:\s*(\S+)", re.IGNORECASE | re.MULTILINE)
_MENTION = re.compile(r"<@[A-Z0-9]+>\s*")


class IntakeMessage(BaseModel):
    """What a ticket is made from, whatever channel it came in on."""

    source: str  # "email" or "slack"
    origin: str  # message id or event id
    sender: str
    subject: str
    body: str
    reply_to: str = ""  # email address, or Slack channel id
    thread: str = ""  # Slack thread ts
    automated: bool = False  # Auto-Submitted mail (RFC 3834), e.g. our own replies


def _clean(text: str, limit: int) -> str:
    return re.sub(r"\s+", " ", text).strip()[:limit]


def ticket_from(msg: IntakeMessage, ticket_id: str) -> Ticket:
    """A ticket from a message: [P1]..[P4] in the subject sets the priority, a line
    "System: WMS" in the body the system (default S4-PRD)."""
    m = _PRIORITY.search(msg.subject)
    s = _SYSTEM.search(msg.body)
    system = s[1].upper() if s and s[1].upper() in SYSTEMS else MAIN_SYSTEM
    title = _clean(_PRIORITY.sub("", msg.subject), 140) or _clean(msg.body, 80) or "(no subject)"
    return Ticket(
        id=ticket_id,
        title=title,
        description=_clean(msg.body, 4000) or title,
        reported_by=_clean(msg.sender, 80),
        priority=m[1].upper() if m else "P3",
        system=system,
        created_at=datetime.now(UTC).isoformat(timespec="seconds"),
    )


# --------------------------------------------------------------------------- email


def parse_email(raw: bytes) -> IntakeMessage:
    mail = BytesParser(policy=policy.default).parsebytes(raw)
    name, address = parseaddr(str(mail.get("From", "")))
    part = mail.get_body(preferencelist=("plain",)) if isinstance(mail, EmailMessage) else None
    body = part.get_content() if part is not None else ""
    msg_id = str(mail.get("Message-ID", "")).strip()
    if not msg_id:
        msg_id = "sha256:" + hashlib.sha256(raw).hexdigest()[:32]
    return IntakeMessage(
        source="email",
        origin=msg_id,
        sender=address or name or "unknown",
        subject=str(mail.get("Subject", "")),
        body=str(body),
        reply_to=address,
        automated=str(mail.get("Auto-Submitted", "no")).strip().lower() != "no",
    )


def is_own_or_automated(settings: Settings, msg: IntakeMessage) -> bool:
    """Mail intake must not answer: our own replies (which land in the same Mailpit inbox)
    and any auto-submitted message. Answering them would make a ticket per reply, forever."""
    own = parseaddr(settings.support_address)[1].lower()
    return msg.automated or msg.sender.lower() == own


def reply_email(settings: Settings, msg: IntakeMessage, ticket: Ticket) -> EmailMessage:
    out = EmailMessage()
    out["From"] = settings.support_address
    out["To"] = msg.reply_to
    out["Subject"] = f"[{ticket.id}] {ticket.title}"
    out["Auto-Submitted"] = "auto-replied"
    if msg.origin and not msg.origin.startswith("sha256:"):
        out["In-Reply-To"] = msg.origin
    out.set_content(
        f"Thanks, we logged your request as {ticket.id} ({ticket.priority}, {ticket.system}).\n\n"
        f"Open it in the console: {settings.console_url}/tickets/{ticket.id}\n\n"
        "A consultant reviews every proposed fix before anything is changed."
    )
    return out


def send_email(settings: Settings, mail: EmailMessage) -> str:
    """Write the reply to the outbox folder (the default), or send it through SMTP_HOST.

    The outbox is INTAKE_OUTBOX, or ``runtime/intake/outbox`` when that is unset. SMTP is
    opt-in: set SMTP_HOST (e.g. the local Mailpit from ``docker compose --profile email``).
    """
    if settings.smtp_host:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as smtp:
            smtp.send_message(mail)
        return f"smtp://{settings.smtp_host}:{settings.smtp_port}"
    outbox = settings.intake_outbox or settings.runtime_dir / "intake" / "outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    path = outbox / f"{stamp}-{mail['Subject'].split(']')[0].strip('[')}.eml"
    path.write_bytes(mail.as_bytes())
    return str(path)


def inbox_files(folder: Path, done: set[str]) -> list[tuple[str, bytes]]:
    """``.eml`` files in ``folder`` not yet read, oldest name first."""
    if not folder.is_dir():
        return []
    return [(p.name, p.read_bytes()) for p in sorted(folder.glob("*.eml")) if p.name not in done]


def mailpit_messages(
    api: str, done: set[str], client: httpx.Client | None = None
) -> list[tuple[str, bytes]]:
    """Unread messages from a Mailpit-style REST API (local SMTP catcher), raw."""
    own = client is None
    c = client or httpx.Client(timeout=10)
    try:
        listing = c.get(f"{api}/api/v1/messages").json()
        out = []
        for m in listing.get("messages", []):
            if m["ID"] in done:
                continue
            out.append((m["ID"], c.get(f"{api}/api/v1/message/{m['ID']}/raw").content))
        return out
    finally:
        if own:
            c.close()


# --------------------------------------------------------------------------- slack


def verify_slack(
    secret: str, timestamp: str, body: bytes, signature: str, now: float | None = None
) -> bool:
    """Slack's v0 request signature: HMAC-SHA256 of ``v0:{timestamp}:{body}``."""
    if not secret or not timestamp or not signature:
        return False
    try:
        age = abs((now if now is not None else time.time()) - int(timestamp))
    except ValueError:
        return False
    if age > SIGNATURE_MAX_AGE_S:
        return False
    base = b"v0:" + timestamp.encode() + b":" + body
    want = "v0=" + hmac.new(secret.encode(), base, hashlib.sha256).hexdigest()
    return hmac.compare_digest(want, signature)


def slack_secret() -> str:
    return os.environ.get("SLACK_SIGNING_SECRET", "")


def parse_slack_event(payload: dict[str, Any]) -> IntakeMessage | None:
    """An app mention (or a direct message) as an intake message; None for anything else."""
    event = payload.get("event") or {}
    if event.get("type") not in ("app_mention", "message") or event.get("bot_id"):
        return None
    if event.get("type") == "message" and event.get("channel_type") != "im":
        return None
    text = _MENTION.sub("", str(event.get("text", ""))).strip()
    if not text:
        return None
    first, _, rest = text.partition("\n")
    return IntakeMessage(
        source="slack",
        origin=str(payload.get("event_id") or event.get("client_msg_id") or event.get("ts")),
        sender=str(event.get("user", "slack-user")),
        subject=first,
        body=rest or first,
        reply_to=str(event.get("channel", "")),
        thread=str(event.get("thread_ts") or event.get("ts") or ""),
    )


def slack_blocks(settings: Settings, ticket: Ticket) -> list[dict[str, Any]]:
    """Block Kit: the ticket line and URL buttons that open the console."""
    url = f"{settings.console_url}/tickets/{ticket.id}"
    return [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"Logged *{ticket.id}* ({ticket.priority}, {ticket.system}): {ticket.title}",
            },
        },
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Open in console"},
                    "url": url,
                    "action_id": "open_ticket",
                    "style": "primary",
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "All tickets"},
                    "url": settings.console_url,
                    "action_id": "open_queue",
                },
            ],
        },
    ]


def post_slack(
    msg: IntakeMessage, blocks: list[dict[str, Any]], text: str, client: httpx.Client | None = None
) -> str:
    """Post the answer with SLACK_BOT_TOKEN (from the environment); otherwise send nothing."""
    token = os.environ.get("SLACK_BOT_TOKEN", "")
    if not token or not msg.reply_to:
        return "not posted (no SLACK_BOT_TOKEN)"
    own = client is None
    c = client or httpx.Client(timeout=10)
    try:
        r = c.post(
            "https://slack.com/api/chat.postMessage",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "channel": msg.reply_to,
                "thread_ts": msg.thread or None,
                "text": text,
                "blocks": blocks,
            },
        )
        ok = r.json().get("ok") is True
        return "posted" if ok else f"slack error: {r.json().get('error', r.status_code)}"
    finally:
        if own:
            c.close()
