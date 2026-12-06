# Demo script

About ten minutes, mock provider only: no API keys, no network, no real mailbox or Slack
workspace. All data is synthetic.

## Setup

```bash
make setup
make reset
make demo-seed            # 14 days of SIMULATED history for the dashboard
MEMORY=on BLAST_RADIUS=on AUDITOR=on INTAKE=on make dev
```

Open http://localhost:3000. The nav shows **Config audit** only because `AUDITOR=on`.

## 1. Outcomes (`/dashboard`)

- The amber banner says how many proposals are simulated. Every number on this page comes from
  the audit log, and `make reset` removes the simulated rows.
- The tiles show proposals, approval rate, rollback rate and median time to proposal.
- Hover a bar to see that day's outcomes. **Show table** gives the same numbers as a table.
- **Hours saved** is labelled an estimate, and its assumptions are listed beside it (from
  `config/outcomes.toml`).
- **Export CSV** downloads one row per proposal.

## 2. Investigate with blast radius (`/tickets/T-1102`)

1. Click **Investigate**. The root cause cites
   `config:T001K/BWKEY=1100#absent` and the transport that was never imported.
2. Above the diff, the **Blast radius** panel shows:
   - **medium** risk;
   - three processes use T001K;
   - the one row that points at the new valuation area (`T001W/WERKS=1100`);
   - the rollback plan.
3. Approve it with a comment. The decision and its risk level go into the audit log.

## 3. The high-risk gate

Stop `make dev` and start it again on the phase 4 data, which has the four high-risk tickets
(and the 24 cross-system ones):

```bash
make reset
DATA_DIR=data/gen-phase4 BLAST_RADIUS=on make dev
```

1. Open `/tickets/T-3101` and investigate it. The fix adds sales org 2000 to a role that **24
   users** hold.
2. The panel is red, and it lists every user who would gain the value.
3. **Approve and apply** stays disabled until you type `APPROVE T-3101` and write a comment. The
   API enforces the same thing: a request without the phrase gets a 422.

## 4. Learning from a fix that did not work

Back on the default data (`make reset`, then `MEMORY=on make dev`):

1. Investigate `T-1001` (month-end batch did not run), approve it, then **Roll back**.
2. The fix library (`/fixes`) now lists it as **Rolled back**.
3. Investigate `T-1002` (daily billing run missing). **Similar past fixes** lists T-1001 and
   marks it "rolled back: did not work". A past fix counts as similar only if it shares at
   least two informative words with the new ticket.
4. The agent saw it as `memory:FIX-…` with the rolled-back note. A memory record alone can never
   support a root-cause sentence, because the citation check needs current evidence too.

## 5. Config audit (`/findings`)

- Nine findings, no ticket, no model. Each cites its rows, for example a batch user who is locked
  while two jobs still run as them.
- **Create ticket** opens a normal ticket (source "Config audit"). It is investigated and
  approved like any other. Nothing changes from the findings page.
- `make audit-eval` re-measures the rules on a seeded copy with planted problems and decoys.

## 6. Intake (no real mailbox)

```bash
cat > /tmp/demo.eml <<'MAIL'
From: Asha Rao <asha@plant.example>
To: support@demo.local
Subject: [P1] Putaway fails in warehouse 712
Message-ID: <demo-1@plant.example>

Since 9:00 every putaway errors out.
System: WMS
MAIL
curl -s -X POST --data-binary @/tmp/demo.eml localhost:8000/intake/email
```

- The response contains the new ticket (`T-8001`, P1, WMS), and the queue shows it
  "via Email".
- With no `SMTP_HOST`, the reply is not sent. Set `INTAKE_OUTBOX=/tmp/outbox` to see the `.eml`
  reply with its console link.
- Posting the same message again returns the same ticket. Slack events work the same way at
  `/intake/slack/events`, with a signature check (see `backend/tests/test_intake.py`).

## Reset

```bash
make reset
```
