"""Email and Slack intake (INTAKE=on) with fake payloads: no network, no real mailbox."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import replace
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import intake
from app.config import load_settings
from app.main import create_app

SECRET = "test-signing-secret"  # a fake value for these tests only


def _mail(
    subject: str, body: str, msg_id: str, sender: str = "Asha Rao <asha@plant.example>"
) -> bytes:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Message-ID"] = (
        sender,
        "support@demo.local",
        subject,
        msg_id,
    )
    m.set_content(body)
    return m.as_bytes()


@pytest.fixture
def settings(tmp_path: Path):  # type: ignore[no-untyped-def]
    return replace(
        load_settings(),
        runtime_dir=tmp_path / "runtime",
        llm_provider="mock",
        intake=True,
        intake_inbox=tmp_path / "inbox",
        intake_outbox=tmp_path / "outbox",
        smtp_host="",
        mailpit_api="",
        console_url="http://console.test",
    )


def test_an_email_becomes_one_ticket_and_gets_one_reply(settings, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    client = TestClient(create_app(settings))
    raw = _mail("[P1] Putaway fails in warehouse 712", "Since 9:00.\nSystem: WMS\n", "<m1@plant>")
    r = client.post("/intake/email", content=raw).json()
    t = r["ticket"]
    assert r["created"] and t["id"] == "T-8001"
    assert (t["priority"], t["system"], t["reported_by"]) == ("P1", "WMS", "asha@plant.example")
    assert t["title"] == "Putaway fails in warehouse 712"
    (reply,) = (tmp_path / "outbox").glob("*.eml")
    text = reply.read_text()
    assert "To: asha@plant.example" in text and "http://console.test/tickets/T-8001" in text
    assert "In-Reply-To: <m1@plant>" in text
    again = client.post("/intake/email", content=raw).json()
    assert not again["created"] and again["ticket"]["id"] == "T-8001"
    assert len(list((tmp_path / "outbox").glob("*.eml"))) == 1
    listed = {x["id"]: x for x in client.get("/tickets").json()}
    assert listed["T-8001"]["source"] == "email"
    actions = [e["action"] for e in client.get("/audit").json()]
    assert actions.count("intake.email") == 1 and "ticket.created" in actions
    # The ticket goes through the normal investigation; the dashboard counts its source.
    client.post("/tickets/T-8001/investigate")
    assert client.get("/outcomes").json()["by_source"] == {"email": 1}


def test_polling_the_inbox_folder(settings, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "a.eml").write_bytes(_mail("Billing run missing", "No invoices today.", "<a@x>"))
    (inbox / "b.eml").write_bytes(_mail("GR blocked", "Plant 1100.", "<b@x>"))
    client = TestClient(create_app(settings))
    first = client.post("/intake/email/poll").json()
    assert [r["ticket"]["id"] for r in first] == ["T-8001", "T-8002"]
    assert client.post("/intake/email/poll").json() == []


def test_mailpit_style_api_is_read_without_a_real_server() -> None:
    raw = _mail("Hello", "Body", "<c@x>")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v1/messages":
            return httpx.Response(200, json={"messages": [{"ID": "abc"}, {"ID": "old"}]})
        assert req.url.path == "/api/v1/message/abc/raw"
        return httpx.Response(200, content=raw)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    got = intake.mailpit_messages("http://mailpit.test", {"old"}, client)
    assert got == [("abc", raw)]


def test_replies_go_through_smtp_when_a_host_is_set(settings, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    sent: list[Any] = []

    class FakeSMTP:
        def __init__(self, host: str, port: int, timeout: float) -> None:
            sent.append((host, port))

        def __enter__(self) -> FakeSMTP:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def send_message(self, mail: EmailMessage) -> None:
            sent.append(mail["To"])

    monkeypatch.setattr(intake.smtplib, "SMTP", FakeSMTP)
    s = replace(settings, smtp_host="localhost", smtp_port=1025)
    msg = intake.parse_email(_mail("x", "y", "<d@x>"))
    ticket = intake.ticket_from(msg, "T-8009")
    assert intake.send_email(s, intake.reply_email(s, msg, ticket)) == "smtp://localhost:1025"
    assert sent == [("localhost", 1025), "asha@plant.example"]


def _signed(body: bytes, ts: int | None = None, secret: str = SECRET) -> dict[str, str]:
    stamp = str(ts if ts is not None else int(time.time()))
    sig = hmac.new(secret.encode(), b"v0:" + stamp.encode() + b":" + body, hashlib.sha256)
    return {"X-Slack-Request-Timestamp": stamp, "X-Slack-Signature": "v0=" + sig.hexdigest()}


def _mention(event_id: str = "Ev1") -> bytes:
    return json.dumps(
        {
            "type": "event_callback",
            "event_id": event_id,
            "event": {
                "type": "app_mention",
                "user": "U123",
                "text": "<@U999> [P2] Deliveries not confirmed\nWMS queue looks stuck",
                "channel": "C42",
                "ts": "1733400000.0001",
            },
        }
    ).encode()


def test_slack_needs_a_valid_fresh_signature(settings, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("SLACK_SIGNING_SECRET", SECRET)
    client = TestClient(create_app(settings))
    body = _mention()
    url = "/intake/slack/events"
    assert client.post(url, content=body).status_code == 401
    assert client.post(url, content=body, headers=_signed(body, secret="wrong")).status_code == 401
    old = _signed(body, ts=int(time.time()) - 600)
    assert client.post(url, content=body, headers=old).status_code == 401
    challenge = json.dumps({"type": "url_verification", "challenge": "xyz"}).encode()
    assert client.post(url, content=challenge, headers=_signed(challenge)).json() == {
        "challenge": "xyz"
    }


def test_a_slack_mention_becomes_a_ticket_with_console_buttons(settings, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("SLACK_SIGNING_SECRET", SECRET)
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    client = TestClient(create_app(settings))
    body = _mention()
    r = client.post("/intake/slack/events", content=body, headers=_signed(body)).json()
    assert r["created"] and r["ticket"]["title"] == "Deliveries not confirmed"
    assert r["ticket"]["priority"] == "P2" and r["posted"] == "not posted (no SLACK_BOT_TOKEN)"
    buttons = r["blocks"][1]["elements"]
    assert buttons[0]["url"] == f"http://console.test/tickets/{r['ticket']['id']}"
    retry = client.post("/intake/slack/events", content=body, headers=_signed(body)).json()
    assert not retry["created"]  # Slack retries the same event id
    actions = [e for e in client.get("/audit").json() if e["action"] == "intake.slack"]
    assert len(actions) == 1 and actions[0]["detail"]["event_id"] == "Ev1"
    bot = json.dumps({"type": "event_callback", "event": {"type": "message", "bot_id": "B1"}})
    ignored = client.post(
        "/intake/slack/events", content=bot.encode(), headers=_signed(bot.encode())
    ).json()
    assert ignored == {"ok": True, "ignored": True}


def test_posting_to_slack_uses_the_token_from_the_environment(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-fake")
    seen: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["auth"] = req.headers["Authorization"]
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json={"ok": True})

    msg = intake.parse_slack_event(json.loads(_mention()))
    assert msg is not None
    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert intake.post_slack(msg, [{"type": "divider"}], "text", client) == "posted"
    assert seen["auth"] == "Bearer xoxb-fake"
    assert seen["body"]["channel"] == "C42" and seen["body"]["thread_ts"] == "1733400000.0001"


def test_intake_is_off_by_default(tmp_path: Path) -> None:
    s = replace(load_settings(), runtime_dir=tmp_path / "rt", llm_provider="mock")
    client = TestClient(create_app(s))
    assert client.post("/intake/email", content=b"x").status_code == 404
    assert client.post("/intake/slack/events", content=b"{}").status_code == 404


def test_replies_go_to_the_runtime_outbox_by_default(settings) -> None:  # type: ignore[no-untyped-def]
    s = replace(settings, intake_outbox=None, smtp_host="")
    msg = intake.parse_email(_mail("[P3] x", "y", "<e@x>"))
    where = intake.send_email(s, intake.reply_email(s, msg, intake.ticket_from(msg, "T-8010")))
    assert Path(where).parent == s.runtime_dir / "intake" / "outbox"
    assert b"http://console.test/tickets/T-8010" in Path(where).read_bytes()


def test_own_replies_and_auto_mail_never_become_tickets(settings, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    # With Mailpit, our replies land in the same inbox the poll reads.
    client = TestClient(create_app(settings))
    client.post("/intake/email", content=_mail("[P2] GR blocked", "Plant 1100.", "<f@x>"))
    (reply,) = (tmp_path / "outbox").glob("*.eml")
    assert b"Auto-Submitted: auto-replied" in reply.read_bytes()
    again = client.post("/intake/email", content=reply.read_bytes()).json()
    assert again["ignored"] and again["ticket"] is None
    bounce = _mail("Out of office", "Back Monday.", "<g@x>").replace(
        b"Subject:", b"Auto-Submitted: auto-generated\nSubject:", 1
    )
    assert client.post("/intake/email", content=bounce).json()["ignored"]
    spoof = _mail("Hi", "x", "<h@x>", sender="support@demo.local")
    assert client.post("/intake/email", content=spoof).json()["ignored"]
    assert [t["id"] for t in client.get("/tickets").json() if t.get("source") == "email"] == [
        "T-8001"
    ]
