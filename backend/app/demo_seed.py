"""Seed the runtime audit log with SIMULATED history for the /dashboard demo.

    make demo-seed            # 14 days of simulated activity, fixed seed

Every entry it writes has actor ``demo-seed`` and ``simulated: true``, and proposal ids
from 900001 up, so it never touches a real proposal; the dashboard counts these apart
and says the data is simulated. It changes nothing in the landscape. Nothing here is a
result: it exists so the dashboard has something to draw. ``make reset`` removes it.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

from app.config import load_settings
from app.main import load_tickets
from app.store import Store

ACTOR = "demo-seed"
FIRST_PROPOSAL = 900001
CATEGORIES = ["config", "auth", "job", "interface", "master_data"]
APPROVERS = ["asha", "ravi", "meera"]


def seed(store: Store, ticket_ids: list[str], *, days: int = 14, seed: int = 7) -> int:
    """Write simulated history ending today; returns the number of simulated proposals."""
    rng = random.Random(seed)
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    pid = FIRST_PROPOSAL
    for back in range(days, 0, -1):
        day = today - timedelta(days=back)
        for _ in range(rng.randint(2, 7)):
            tid = rng.choice(ticket_ids)
            t = day + timedelta(hours=rng.uniform(8, 18))
            source = rng.choices(["console", "email", "slack"], [6, 3, 1])[0]

            def log(
                action: str,
                when: datetime,
                actor: str = ACTOR,
                *,
                tid: str = tid,
                pid: int = pid,
                **detail: object,
            ) -> None:
                store.audit(
                    actor,
                    action,
                    ticket_id=tid,
                    proposal_id=None if action == "investigate.start" else pid,
                    at=when.isoformat(timespec="seconds"),
                    simulated=True,
                    **detail,
                )

            log("investigate.start", t, source=source)
            escalate = rng.random() < 0.15
            done = t + timedelta(seconds=rng.uniform(20, 140))
            log(
                "investigate.done",
                done,
                source=source,
                category=rng.choice(CATEGORIES),
                escalate=escalate,
                confidence=round(rng.uniform(0.55, 0.95), 2),
            )
            if not escalate and rng.random() < 0.9:
                decided = done + timedelta(minutes=rng.uniform(3, 240))
                who = f"{rng.choice(APPROVERS)} (simulated)"
                if rng.random() < 0.78:
                    risk = rng.choices(["low", "medium", "high"], [6, 3, 1])[0]
                    log("decision.approve", decided, actor=who, risk=risk)
                    if rng.random() < 0.06:
                        log("rollback", decided + timedelta(hours=rng.uniform(1, 20)), actor=who)
                else:
                    log("decision.reject", decided, actor=who)
            pid += 1
    return pid - FIRST_PROPOSAL


def main() -> None:
    settings = load_settings()
    store = Store(settings.db_path)
    ids = sorted(load_tickets(settings.tickets_dir))
    n = seed(store, ids)
    print(f"Wrote {n} SIMULATED proposals to {settings.db_path} (make reset removes them).")


if __name__ == "__main__":
    main()
