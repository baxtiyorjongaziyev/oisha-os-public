"""Tetamuraning dars jadvali davomatda hisobga olinadi."""
from datetime import datetime

import pytest

from src.services.core.attendance import class_hours, lunch_watch
from tests.test_attendance_auto import FAR_LAT, LAT, TZ5, env, events, loc  # noqa: F401

TETAMURA = 7100000001


def at(day, hhmm):
    h, m = map(int, hhmm.split(":"))
    return datetime(2026, 12, day, h, m, tzinfo=TZ5)


@pytest.fixture
async def senv(env):  # noqa: F811
    db, svc, clock, epoch = env
    db.conn.execute("INSERT INTO employees VALUES (2, ?, 'Tetamura', 'sales', 1)", [TETAMURA])
    return db, svc, clock, epoch


# 2026-12-21 dushanba, 22 seshanba, 23 chorshanba, 25 juma, 26 shanba
@pytest.mark.parametrize("day,hhmm,status,late", [
    (21, "14:35", "ON_TIME", 0),
    (21, "15:05", "LATE", 30),
    (22, "10:30", "LATE", 30),
    (26, "14:40", "ON_TIME", 0),
])
async def test_check_in_counts_from_first_office_block(senv, day, hhmm, status, late):
    db, svc, clock, _ = senv
    clock.t = at(day, hhmm)
    assert await loc(db, svc, clock, LAT, tg=TETAMURA) == "check_in"
    row = db.conn.execute("SELECT status, minutes_late FROM attendance_events").fetchone()
    assert (row["status"], row["minutes_late"]) == (status, late)


async def test_other_staff_keep_ten_oclock(senv):
    db, svc, clock, _ = senv
    clock.t = at(21, "14:35")
    await loc(db, svc, clock, LAT)
    assert db.conn.execute("SELECT minutes_late FROM attendance_events").fetchone()[0] == 275


async def test_saturday_ends_at_17(senv):
    shift = await class_hours.shift_for(senv[0], 2, "2026-12-26")
    assert (shift.start.isoformat(), shift.end.isoformat()) == ("14:35:00", "17:00:00")


async def test_no_auto_leave_while_in_class_then_leaves_in_evening(senv):
    db, svc, clock, epoch = senv
    clock.t = at(23, "10:00")
    await loc(db, svc, clock, LAT, tg=TETAMURA)
    clock.t = at(23, "13:20")
    await loc(db, svc, clock, FAR_LAT, tg=TETAMURA)
    epoch["t"] += 4 * 3600
    clock.t = at(23, "17:20")  # yoʻlda, 17:35 da qaytadi
    assert await loc(db, svc, clock, FAR_LAT, tg=TETAMURA) is None
    clock.t = at(23, "19:05")
    assert await loc(db, svc, clock, FAR_LAT, tg=TETAMURA) == "check_out"
    assert events(db) == ["check_in", "check_out"]


@pytest.mark.parametrize("day,expected", [(23, []), (24, ["Tetamura"])])
async def test_lunch_alert_skips_class_days_only(senv, day, expected):
    db, svc, clock, epoch = senv
    clock.t = at(day, "10:00")
    await loc(db, svc, clock, LAT, tg=TETAMURA)
    epoch["t"] = int(at(day, "13:20").timestamp())
    clock.t = at(day, "13:20")
    await loc(db, svc, clock, FAR_LAT, tg=TETAMURA)
    late = await lunch_watch.find_late_returners(db, at(day, "14:15"))
    assert [x.name for x in late] == expected


def test_unknown_staff_is_never_in_class():
    assert not class_hours.away_for_class(111, at(23, "14:30"))
    assert not class_hours.away_for_class(None, at(23, "14:30"))
    assert class_hours.away_for_class(TETAMURA, at(23, "14:30"))
