"""High-risk dev tickets for the blast-radius check (split ``risk_dev``).

Four S4-PRD tickets in the phase 4 landscape (data/gen-phase4) whose labelled fix is
high risk under ``config/blast_radius.toml``, so the console asks for the typed
confirmation. ``cross_gen.generate`` builds them after the cross-system tickets and
checks each labelled fix really comes out high.

- ``r_role_value_wide``: a value missing from a role that 24 users hold; adding it
  gives it to all of them.
- ``r_plant_valuation``: an existing plant's valuation area was changed to one that
  does not exist; the fix changes a T001W row that four processes use.
- ``r_material_deletion_flag``: a material was flagged for deletion in a plant by
  mistake; the fix changes a MARC row that four processes use.
- ``r_batch_user_many_jobs``: a batch user that seven job steps run as is locked.
"""

from __future__ import annotations

from datetime import timedelta

from cross_gen import PEOPLE, Cross, XCase, _when

FIRST_ID = 3101


def r_role_value_wide(c: Cross) -> XCase:
    rng = c.rng
    role = "Z_SD_DESK_ALL"
    users = [c.user() for _ in range(24)]
    for u in users:
        c.add(
            "AGR_USERS",
            {"AGR_NAME": role, "UNAME": u, "FROM_DAT": "20250101", "TO_DAT": "99991231"},
        )
    c.add(
        "AGR_1251", {"AGR_NAME": role, "OBJECT": "V_VBAK_VKO", "FIELD": "VKORG", "VALUES": ["1000"]}
    )
    c.add(
        "AGR_1251",
        {"AGR_NAME": role, "OBJECT": "V_VBAK_VKO", "FIELD": "ACTVT", "VALUES": ["01", "02", "03"]},
    )
    when = _when(rng)
    user = users[rng.randrange(len(users))]
    su = c.su53_entry(
        user, when - timedelta(minutes=6), "VA01", "V_VBAK_VKO", {"VKORG": "2000", "ACTVT": "01"}
    )
    return XCase(
        "r_role_value_wide",
        "auth",
        "Cannot create sales orders for sales org 2000",
        "Our desk now also takes orders for sales org 2000, but VA01 says I am not authorized.",
        user,
        when,
        f"AGR_1251/AGR_NAME={role},FIELD=VKORG,OBJECT=V_VBAK_VKO",
        "add_auth_value",
        [
            {
                "op": "add_auth_value",
                "role": role,
                "object": "V_VBAK_VKO",
                "field": "VKORG",
                "value": "2000",
            }
        ],
        "S4-PRD",
        "S4-PRD",
        evidence=[su, f"auth:AGR_1251/AGR_NAME={role},FIELD=VKORG,OBJECT=V_VBAK_VKO"],
    )


def r_plant_valuation(c: Cross) -> XCase:
    rng = c.rng
    werks = c.plant()
    row = next(r for r in c.rows("T001W") if r["WERKS"] == werks)
    row["BWKEY"] = "1009"
    when = _when(rng)
    cd = c.cdhdr(
        when - timedelta(days=1),
        rng.choice(PEOPLE),
        "OX10",
        "T001W",
        f"WERKS={werks}",
        "BWKEY",
        "1000",
        "1009",
    )
    return XCase(
        "r_plant_valuation",
        "config",
        f"Goods receipt in plant {werks}: valuation area 1009 not defined",
        f"Since yesterday every goods receipt in plant {werks} fails with 'Valuation area 1009 "
        "is not defined'.",
        rng.choice(PEOPLE),
        when,
        f"T001W/WERKS={werks}",
        "update_row",
        [
            {
                "op": "update_row",
                "table": "T001W",
                "key": {"WERKS": werks},
                "field": "BWKEY",
                "old": "1009",
                "new": "1000",
            }
        ],
        "S4-PRD",
        "S4-PRD",
        evidence=[cd, f"config:T001W/WERKS={werks}", "config:T001K/BWKEY=1009#absent"],
    )


def r_material_deletion_flag(c: Cross) -> XCase:
    rng = c.rng
    matnr = c.fresh(lambda: f"FG-{rng.randint(5000, 5999)}")
    c.add(
        "MARA",
        {
            "MATNR": matnr,
            "MTART": "FERT",
            "MAKTX": f"Drive unit {matnr[3:]}",
            "MEINS": "EA",
            "LVORM": "",
        },
    )
    c.add(
        "MARC",
        {
            "MATNR": matnr,
            "WERKS": "1100",
            "DISMM": "PD",
            "BESKZ": "E",
            "BKLAS": "7920",
            "LVORM": "X",
        },
    )
    when = _when(rng)
    cd = c.cdhdr(
        when - timedelta(hours=20),
        rng.choice(PEOPLE),
        "MM06",
        "MARC",
        f"MATNR={matnr},WERKS=1100",
        "LVORM",
        "",
        "X",
    )
    return XCase(
        "r_material_deletion_flag",
        "master_data",
        f"{matnr} blocked in plant 1100: flagged for deletion",
        f"Sales orders and production orders for {matnr} in plant 1100 fail with 'Material "
        f"{matnr} is flagged for deletion'. It is an active product.",
        rng.choice(PEOPLE),
        when,
        f"MARC/MATNR={matnr},WERKS=1100",
        "update_row",
        [
            {
                "op": "update_row",
                "table": "MARC",
                "key": {"MATNR": matnr, "WERKS": "1100"},
                "field": "LVORM",
                "old": "X",
                "new": "",
            }
        ],
        "S4-PRD",
        "S4-PRD",
        evidence=[cd, f"md:MARC/MATNR={matnr},WERKS=1100"],
    )


def r_batch_user_many_jobs(c: Cross) -> XCase:
    rng = c.rng
    user = c.user("B", cls="BATCH")
    next(r for r in c.rows("USR02") if r["BNAME"] == user)["UFLAG"] = "64"
    jobs = [f"ZFI_SETTLE_{n:02d}" for n in range(1, 8)]
    for job in jobs:
        c.add(
            "TBTCP",
            {
                "JOBNAME": job,
                "STEPCOUNT": "1",
                "PROGNAME": "ZFI_SETTLEMENT",
                "VARIANT": "",
                "AUTHCKNAM": user,
                "SCHEDULE": "daily 01:00",
            },
        )
    when = _when(rng)
    cd = c.cdhdr(
        when - timedelta(hours=8),
        rng.choice(PEOPLE),
        "SU01",
        "USR02",
        f"BNAME={user}",
        "UFLAG",
        "0",
        "64",
    )
    return XCase(
        "r_batch_user_many_jobs",
        "job",
        "All nightly settlement jobs cancelled",
        "None of the ZFI_SETTLE jobs ran last night; all seven show cancelled in SM37.",
        rng.choice(PEOPLE),
        when,
        f"USR02/BNAME={user}",
        "update_row",
        [
            {
                "op": "update_row",
                "table": "USR02",
                "key": {"BNAME": user},
                "field": "UFLAG",
                "old": "64",
                "new": "0",
            }
        ],
        "S4-PRD",
        "S4-PRD",
        evidence=[cd, f"auth:USR02/BNAME={user}", f"config:TBTCP/JOBNAME={jobs[0]},STEPCOUNT=1"],
    )


TEMPLATES = [r_role_value_wide, r_plant_valuation, r_material_deletion_flag, r_batch_user_many_jobs]


def build_risk(c: Cross) -> dict[str, XCase]:
    return {f"T-{FIRST_ID + n}": make(c) for n, make in enumerate(TEMPLATES)}
