import stat
from datetime import date

from mirrordash_tesla.insurance import InsuranceStore, anniversary, insurance_status

# One fixed day for the suite, mid-year and mid-month: 2026-06-10.
TODAY = date(2026, 6, 10)
START = date(2026, 1, 1)


def status(tmp_path, *, start=START, at_start=10000, allowed=15000, odometer=12000, today=TODAY):
    return insurance_status(start, at_start, allowed, odometer, today, InsuranceStore(str(tmp_path)))


def test_first_period_uses_the_owners_odometer(tmp_path):
    s = status(tmp_path)
    assert s.used_km == 2000 and s.remaining_km == 13000 and s.allowed_km == 15000
    assert s.used_share == 2000 / 15000
    assert s.period_start == START and s.period_end == date(2027, 1, 1)
    assert s.days_left == 205
    assert s.expected_share == 160 / 365


def test_incomplete_settings_or_no_odometer_give_none(tmp_path):
    assert status(tmp_path, start=None) is None
    assert status(tmp_path, at_start=None) is None
    assert status(tmp_path, allowed=0) is None
    assert status(tmp_path, odometer=None) is None
    assert status(tmp_path, start=date(2026, 7, 1)) is None  # not started yet


def test_over_the_allowance_goes_negative(tmp_path):
    s = status(tmp_path, odometer=26000)
    assert s.remaining_km == -1000 and s.used_share > 1


def test_ahead_flag_needs_more_than_ten_points(tmp_path):
    # expected share is 0.438 on this date
    assert not status(tmp_path, odometer=10000 + int(15000 * 0.53)).ahead
    assert status(tmp_path, odometer=10000 + int(15000 * 0.55)).ahead


def test_period_rolls_and_first_odometer_after_anniversary_is_stored(tmp_path):
    day = date(2027, 1, 3)
    first = status(tmp_path, odometer=16000, today=day)
    assert first.period_start == date(2027, 1, 1) and first.used_km == 0
    later = status(tmp_path, odometer=17500, today=date(2027, 3, 1))  # same period: start odometer kept
    assert later.used_km == 1500
    assert InsuranceStore(str(tmp_path)).load()["odometer_at_start"] == 16000


def test_second_rollover_stores_a_new_start(tmp_path):
    status(tmp_path, odometer=16000, today=date(2027, 1, 3))
    s = status(tmp_path, odometer=31000, today=date(2028, 1, 2))
    assert s.period_start == date(2028, 1, 1) and s.used_km == 0


def test_no_odometer_after_rollover_gives_none_and_stores_nothing(tmp_path):
    assert status(tmp_path, odometer=None, today=date(2027, 2, 1)) is None
    assert InsuranceStore(str(tmp_path)).load() == {}


def test_changed_settings_reset_the_store(tmp_path):
    status(tmp_path, odometer=16000, today=date(2027, 1, 3))
    s = status(tmp_path, at_start=10500, odometer=18000, today=date(2027, 2, 1))
    assert s.used_km == 0  # store reset: today's odometer starts the period again


def test_feb_29_start(tmp_path):
    leap = date(2024, 2, 29)
    assert anniversary(leap, 1) == date(2025, 2, 28)
    assert anniversary(leap, 4) == date(2028, 2, 29)
    s = status(tmp_path, start=leap, at_start=0, odometer=5000, today=date(2025, 2, 28))
    assert s.period_start == date(2025, 2, 28)
    s = status(tmp_path, start=leap, at_start=0, odometer=5000, today=date(2025, 2, 27))
    assert s.period_start == leap and s.period_end == date(2025, 2, 28)


def test_store_survives_a_broken_file_and_writes_whole_files(tmp_path):
    store = InsuranceStore(str(tmp_path))
    (tmp_path / "insurance.json").write_text("{broken", encoding="utf-8")
    assert store.load() == {}
    store.save({"a": 1})
    assert store.load() == {"a": 1}
    assert not (tmp_path / "insurance.json.tmp").exists()
    assert InsuranceStore(None).load() == {}


def test_the_insurance_file_is_private(tmp_path):
    InsuranceStore(str(tmp_path)).save({"x": 1})
    assert stat.S_IMODE((tmp_path / "insurance.json").stat().st_mode) == 0o600
