from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from mirrordash_tesla.budget import BASE_INTERVALS, Budget
from mirrordash_tesla.vehicle import Activity

STHLM = ZoneInfo("Europe/Stockholm")
# Fixed default moment: 2026-06-10 10:30 in Stockholm (a third of the way into a 30-day month).


class Clock:
    def __init__(self, moment=None):
        self.now = moment or datetime(2026, 6, 10, 10, 30, tzinfo=STHLM)

    def __call__(self):
        return self.now


def make(tmp_path, limit=1000, clock=None, tz="Europe/Stockholm"):
    return Budget(str(tmp_path), limit, clock or Clock(), tz)


def test_record_and_remaining(tmp_path):
    budget = make(tmp_path)
    budget.record()
    budget.record(4)
    assert (budget.used, budget.remaining, budget.exhausted) == (5, 995, False)


def test_persists_between_instances(tmp_path):
    make(tmp_path).record(7)
    assert make(tmp_path).used == 7


def test_resets_at_new_month(tmp_path):
    clock = Clock()
    budget = make(tmp_path, clock=clock)
    budget.record(50)
    clock.now = datetime(2026, 7, 1, 0, 5, tzinfo=STHLM)
    assert budget.used == 0
    assert make(tmp_path, clock=clock).used == 0


def test_month_changes_in_the_mirrors_time_zone(tmp_path):
    # 22:30 UTC on 30 June is already 00:30 on 1 July in Stockholm, but still June in UTC
    moment = datetime(2026, 6, 30, 22, 30, tzinfo=ZoneInfo("UTC"))
    stockholm = make(tmp_path, clock=Clock(moment))
    stockholm.record(3)
    utc_dir = tmp_path / "utc"
    utc_dir.mkdir()
    utc = make(utc_dir, clock=Clock(moment), tz="UTC")
    utc.record(3)
    later = Clock(datetime(2026, 7, 1, 0, 0, tzinfo=ZoneInfo("UTC")))
    stockholm.clock = later
    utc.clock = later
    assert stockholm.used == 3  # already July at 22:30 UTC, recorded in July
    assert utc.used == 0  # June's 3 reset when July began


def test_no_stretch_when_on_plan(tmp_path):
    budget = make(tmp_path)  # a third of the month gone
    budget.record(300)
    assert budget.next_interval(Activity.PARKED) == BASE_INTERVALS[Activity.PARKED]


def test_stretches_when_ahead_of_plan(tmp_path):
    budget = make(tmp_path)
    budget.record(600)  # twice the plan
    interval = budget.next_interval(Activity.DRIVING)
    assert interval == pytest.approx(BASE_INTERVALS[Activity.DRIVING] * 600 / 1000 / (9.4375 / 30))
    assert interval > BASE_INTERVALS[Activity.DRIVING]


def test_stretch_is_capped(tmp_path):
    early = Clock(datetime(2026, 6, 2, 10, 30, tzinfo=STHLM))
    budget = make(tmp_path, limit=1000, clock=early)
    budget.record(500)  # 16 times the plan
    assert budget.next_interval(Activity.CHARGING) == BASE_INTERVALS[Activity.CHARGING] * 10


def test_exhausted_waits_until_next_month(tmp_path):
    budget = make(tmp_path, limit=10)
    budget.record(10)
    assert budget.exhausted
    expected = (datetime(2026, 7, 1, tzinfo=STHLM) - datetime(2026, 6, 10, 10, 30, tzinfo=STHLM)).total_seconds()
    assert budget.next_interval(Activity.DRIVING) == expected
