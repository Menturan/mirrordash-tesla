import json
import stat
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from mirrordash_tesla.budget import Budget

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


def test_spacing_is_the_base_when_on_or_behind_plan(tmp_path):
    budget = make(tmp_path)  # 9.4375 of 30 days gone: the plan is about 315 of 1000
    budget.record(300)
    assert budget.spacing(180) == 180
    budget.record(100)  # 400: ahead now
    assert budget.spacing(180) > 180


def test_spacing_paces_when_ahead_of_plan(tmp_path):
    budget = make(tmp_path)
    budget.record(600)  # nearly twice the plan
    left = (datetime(2026, 7, 1, tzinfo=STHLM) - datetime(2026, 6, 10, 10, 30, tzinfo=STHLM)).total_seconds()
    assert budget.spacing(180) == pytest.approx(left / 400)
    assert budget.spacing(180) > 180


def test_spacing_never_goes_below_the_base_even_when_ahead(tmp_path):
    budget = make(tmp_path, limit=100000)  # plenty left: left / remaining is tiny
    budget.record(60000)
    assert budget.spacing(600) == 600


def test_continuous_polling_cannot_exhaust_the_budget_before_the_month_ends(tmp_path):
    clock = Clock(datetime(2026, 6, 1, 0, 0, tzinfo=STHLM))
    budget = make(tmp_path, limit=500, clock=clock)
    end = datetime(2026, 7, 1, tzinfo=STHLM)
    reads = 0
    while clock.now < end:
        assert not budget.exhausted
        budget.record()
        reads += 1
        clock.now = clock.now + timedelta(seconds=budget.spacing(60))  # a read every minute if allowed
    assert 400 < reads <= 500  # it used (nearly) all of the budget, and never ran out before the month ended


def test_exhausted_waits_until_next_month(tmp_path):
    budget = make(tmp_path, limit=10)
    budget.record(10)
    assert budget.exhausted
    expected = (datetime(2026, 7, 1, tzinfo=STHLM) - datetime(2026, 6, 10, 10, 30, tzinfo=STHLM)).total_seconds()
    assert budget.spacing(180) == expected


def test_exhausted_wait_is_in_real_seconds_across_a_dst_change(tmp_path):
    clock = Clock(datetime(2026, 3, 28, 12, 0, tzinfo=STHLM))  # clocks go forward on 29 March
    budget = make(tmp_path, limit=1, clock=clock)
    budget.record()
    utc = ZoneInfo("UTC")  # real seconds: 3 days 12 hours minus the hour that DST skips
    assert budget.spacing(180) == (datetime(2026, 4, 1, tzinfo=STHLM).astimezone(utc) - clock.now.astimezone(utc)).total_seconds()
    assert budget.spacing(180) == 3.5 * 86400 - 3600


def test_the_counts_are_saved_per_month(tmp_path):
    make(tmp_path).record(7)
    assert json.loads((tmp_path / "budget.json").read_text()) == {"months": {"2026-06": 7}}


def test_the_old_single_month_format_is_still_read(tmp_path):
    (tmp_path / "budget.json").write_text(json.dumps({"month": "2026-06", "used": 41}))
    budget = make(tmp_path)
    assert budget.used == 41
    budget.record()
    assert json.loads((tmp_path / "budget.json").read_text()) == {"months": {"2026-06": 42}}
    (tmp_path / "budget.json").write_text(json.dumps({"month": "2026-05", "used": 41}))
    assert make(tmp_path).used == 0  # another month's count is not this month's


@pytest.mark.parametrize("junk", ["{broken", json.dumps({"months": "x"}), json.dumps({"months": {"2026-06": "x"}}),
                                  json.dumps([1])])
def test_a_broken_budget_file_counts_from_zero(tmp_path, junk):
    (tmp_path / "budget.json").write_text(junk)
    assert make(tmp_path).used == 0


def test_a_clock_that_jumps_to_another_month_and_back_keeps_the_current_months_count(tmp_path):
    clock = Clock()
    budget = make(tmp_path, clock=clock)
    budget.record(50)
    clock.now = datetime(2026, 4, 30, 10, 30, tzinfo=STHLM)  # a Pi that booted with a wrong clock
    assert budget.used == 0
    budget.record(3)
    clock.now = datetime(2026, 6, 10, 10, 40, tzinfo=STHLM)  # NTP corrected it
    assert budget.used == 50
    assert make(tmp_path, clock=clock).used == 50


def test_only_the_last_three_months_are_kept_and_the_current_one_always(tmp_path):
    clock = Clock()
    budget = make(tmp_path, clock=clock)
    for month in (1, 2, 3, 4, 5, 6):
        clock.now = datetime(2026, month, 10, 10, 30, tzinfo=STHLM)
        budget.record(month)
    assert json.loads((tmp_path / "budget.json").read_text())["months"] == {"2026-04": 4, "2026-05": 5, "2026-06": 6}
    clock.now = datetime(1970, 1, 1, 1, 0, tzinfo=STHLM)  # a clock far in the past: it counts, but costs no month
    budget.record()
    assert json.loads((tmp_path / "budget.json").read_text())["months"] == {"2026-05": 5, "2026-06": 6, "1970-01": 1}


def test_one_bad_month_entry_does_not_reset_the_others_and_counts_never_go_below_zero(tmp_path):
    (tmp_path / "budget.json").write_text(json.dumps({"months": {
        "2026-06": 12, "2026-05": "x", "2026-04": None, "2026-03": -5, "2026-02": 1e999, "2026-01": [1]}}))
    budget = make(tmp_path)
    assert budget.used == 12
    assert budget._counts["2026-03"] == 0
    assert set(budget._counts) == {"2026-06", "2026-03"}


def test_the_budget_file_is_private(tmp_path):
    budget = make(tmp_path)
    budget.record()
    assert stat.S_IMODE((tmp_path / "budget.json").stat().st_mode) == 0o600


@pytest.mark.parametrize("month", [["2026-06"], {"a": 1}, None, 5])
def test_an_old_format_file_with_a_month_that_is_not_text_is_skipped(tmp_path, month):
    (tmp_path / "budget.json").write_text(json.dumps({"month": month, "used": 7}))
    assert make(tmp_path).used == 0
