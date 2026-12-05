# Synthetic dataset

**Everything in this folder is made up.** The company ("Kestrel Manufacturing"),
users, vendors, customers, materials, transports and log lines are invented. No
data comes from a real SAP system or a real customer.

The table and field names (NRIV, T001K, AGR_1251, EDP21, MARC, ...) follow SAP
conventions so the tickets read like real application-management work, but the
tables are simplified to a few fields each.

## Layout

| Path | Contents |
|---|---|
| `tickets/` | 25 tickets, one JSON each, written the way business users write them |
| `landscape/config/` | Config tables (number ranges, plants, pricing, tax codes, account determination, partner profiles, variants, job steps), a transport list (E070) and a change log (CDHDR) |
| `landscape/auth/` | User master (USR02), role assignments (AGR_USERS), role values (AGR_1251), SU53 snapshots |
| `landscape/master/` | Material, vendor and customer master data |
| `landscape/idoc/` | IDoc control records (EDIDC) and status records (EDIDS) |
| `landscape/logs/` | SM37 job logs, SM21 system logs, ST22 short dumps |
| `ground_truth.json` | Expected root cause and fix per ticket. **Only `eval/` reads it.** |

The landscape is a snapshot of one system, `S4-PRD`, taken on 2026-12-03.

## Design

- **5 categories:** background jobs (4), configuration (5), authorizations (5),
  interfaces/IDocs (5), master data (4).
- **Noise:** every SM21 day has unrelated lines; there are unrelated dumps,
  failed IDocs for other partners, and change-log entries that don't matter.
- **Misleading symptoms (5 tickets):** T-1004 blames memory (a real memory dump
  happened that night, in another job), T-1105 blames a closed period (the period
  is open), T-1203 blames a password (the user did reset it, but the failure is an
  authorization check), T-1303 blames the vendor's system (there was an RFC timeout,
  but it recovered), T-1402 blames the payment program.
- **Cross-ticket decoys:** plant 1100 has a config gap (T-1102) and a user with an
  authorization gap there (T-1204); vendor 100512 has a blocked duplicate (100513).
- **Unsolvable (2 tickets):** T-1501 (general slowness; there is no performance
  data in the snapshot) and T-1502 (raised against `ECC-PRD`, which isn't in the
  snapshot). The right answer for both is to escalate.

## Evidence IDs

Every record a tool returns has a stable ID that the agent cites:

| Source | Example |
|---|---|
| Table row | `config:T001K/BWKEY=1000`, `md:MARC/MATNR=FG-310,WERKS=1100`, `auth:USR02/BNAME=JSMITH` |
| Row that does not exist | `config:T001K/BWKEY=1100#absent` |
| Job log line | `log:SM37/ZFI_PERIOD_CLOSE/2026-11-28#L3` |
| System log line | `log:SM21/2026-11-29#L4` |
| Short dump | `dump:ST22/20261126031158-BATCH_MM` |
| IDoc | `idoc:0000000000004711/EDIDC`, `idoc:0000000000004711/EDIDS#2` |
| SU53 snapshot | `auth:SU53/MPATEL/2026-11-30T10:08:41` |

Key fields inside an ID are sorted alphabetically, so the same row always gets
the same ID. A root-cause object is the table part of an ID, for example
`T001K/BWKEY=1100`.
