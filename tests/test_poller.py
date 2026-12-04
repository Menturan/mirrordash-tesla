"""The poll decisions are pure: they take `now` and give back times, so no fakes are needed."""

from datetime import timedelta

import pytest

from mirrordash_tesla.fleet import poller as P
from mirrordash_tesla.fleet.schedule import Schedule
from mirrordash_tesla.vehicle import Activity

from .fleet_helpers import NOW

PLAIN = lambda base: base  # no pacing pressure


def later(seconds):
    return NOW + timedelta(seconds=seconds)


def test_constants_are_the_specified_ones():
    assert (P.DRIVING_READ, P.CHARGING_READ, P.SUSPEND, P.LIST_INTERVAL) == (180, 600, 21 * 60, 600)


def due(schedule, spacing=PLAIN):
    return P.read_due_at(NOW, schedule, spacing)


def test_a_car_that_just_woke_is_read_at_once_even_when_a_read_is_not_due():
    assert due(Schedule(next_read_at=later(900), was_asleep=True)) == NOW


def test_nothing_planned_is_read_at_once_a_saved_plan_is_followed():
    assert due(Schedule()) == NOW  # the first start ever
    assert due(Schedule(next_read_at=later(900))) == later(900)  # after a restart: the saved suspension holds


def test_an_online_car_is_read_only_when_the_next_read_is_due():
    assert due(Schedule(next_read_at=later(1))) > NOW
    assert due(Schedule(next_read_at=later(-5))) <= NOW


def test_no_read_comes_sooner_than_the_spacing_after_the_last_attempt_a_wake_read_included():
    assert due(Schedule(last_attempt=later(-100), was_asleep=True)) == later(80)  # 180 s after the attempt
    assert due(Schedule(last_attempt=later(-100), next_read_at=later(-5))) == later(80)
    assert due(Schedule(last_attempt=later(-100), next_read_at=later(900))) == later(900)
    assert due(Schedule(last_attempt=later(-100), was_asleep=True), lambda base: base * 4) == later(620)


def test_the_wait_after_failed_reads_doubles_from_10_minutes_up_to_2_hours():
    assert [P.failure_wait(n) for n in range(1, 8)] == [600, 1200, 2400, 4800, 7200, 7200, 7200]
    assert P.failure_wait(10**6) == 7200


def test_a_failure_plans_the_backoff_and_a_longer_retry_after_wins():
    plan = P.plan_after_failure(NOW, 2, None)
    assert plan.next_read_at == later(1200) and plan.next_poll_at == later(600)
    assert P.plan_after_failure(NOW, 1, later(3600)).next_read_at == later(3600)
    assert P.plan_after_failure(NOW, 1, later(5)).next_read_at == later(600)


def result(**changes):
    values = {"listed_asleep": False, "attempted": True, "failed": False, "problem": None,
              "activity": Activity.PARKED, "spacing": PLAIN, "busy_until": None}
    return P.after_read(NOW, Schedule(next_read_at=later(-1), failures=2, was_asleep=True),
                        **{**values, **changes})


def test_a_successful_read_resets_the_failures_and_the_wake_mark():
    schedule, plan = result()
    assert (schedule.failures, schedule.was_asleep, schedule.last_attempt) == (0, False, NOW)
    assert plan.next_read_at == later(21 * 60)


def test_a_billable_failure_counts_and_is_not_a_wake_even_when_the_car_answered_408():
    schedule, plan = result(failed=True, problem="unavailable")
    assert (schedule.failures, schedule.was_asleep, schedule.last_attempt) == (3, False, NOW)
    assert plan.next_read_at == later(2400)


def test_an_unbillable_failure_keeps_the_count_and_retries_in_10_minutes_but_still_marks_the_attempt():
    schedule, plan = result(problem="unavailable")
    assert (schedule.failures, schedule.last_attempt) == (2, NOW)
    assert plan.next_read_at == later(-1) and plan.next_poll_at == later(600)


def test_a_list_that_says_asleep_marks_a_wake_and_makes_no_attempt():
    schedule, plan = result(listed_asleep=True, attempted=False, activity=Activity.ASLEEP)
    assert (schedule.was_asleep, schedule.last_attempt, schedule.failures) == (True, None, 2)
    assert plan.next_poll_at == later(600)


def test_a_wrong_clock_leaves_times_that_are_dropped_but_a_near_future_is_kept():
    horizon = timedelta(days=1)
    bad = Schedule(next_read_at=later(2 * 86400), last_attempt=later(60)).sane(NOW, horizon)
    assert bad.next_read_at is None and bad.last_attempt is None
    good = Schedule(next_read_at=later(3600), last_attempt=later(-60)).sane(NOW, horizon)
    assert good.next_read_at == later(3600) and good.last_attempt == later(-60)


def test_the_schedule_round_trips_and_a_broken_one_is_the_default():
    schedule = Schedule(later(5), later(-5), True, 3)
    assert Schedule.from_dict(schedule.to_dict()) == schedule
    assert Schedule.from_dict({"failures": "x", "next_read_at": "junk", "was_asleep": 1}) == Schedule()
    assert Schedule.from_dict(None) == Schedule()


def test_driving_is_read_every_180_seconds():
    plan = P.plan_after_read(NOW, Activity.DRIVING, PLAIN)
    assert plan.next_read_at == plan.next_poll_at == later(180)


def test_charging_is_read_every_600_seconds():
    plan = P.plan_after_read(NOW, Activity.CHARGING, PLAIN)
    assert plan.next_read_at == plan.next_poll_at == later(600)


@pytest.mark.parametrize("activity", [Activity.PARKED, Activity.UNKNOWN])
def test_a_parked_car_is_left_alone_for_21_minutes_but_the_list_is_checked_every_10(activity):
    plan = P.plan_after_read(NOW, activity, PLAIN)
    assert plan.next_read_at == later(21 * 60)
    assert plan.next_poll_at == later(600)


def test_the_budget_spacing_stretches_every_read_time():
    double = lambda base: base * 2
    assert P.plan_after_read(NOW, Activity.DRIVING, double).next_read_at == later(360)
    assert P.plan_after_read(NOW, Activity.PARKED, double).next_read_at == later(42 * 60)


def test_while_suspended_the_list_is_checked_every_10_minutes_and_then_when_the_read_is_due():
    read_due = later(21 * 60)
    first = P.plan_without_read(NOW, read_due)
    assert (first.next_read_at, first.next_poll_at) == (read_due, later(600))
    last = P.plan_without_read(later(20 * 60), read_due)  # only 60 s to the read
    assert last.next_poll_at == read_due


def test_after_the_suspension_a_car_that_slept_is_not_read_but_one_still_online_is():
    read_due = later(21 * 60)
    now = read_due
    assert P.read_due_at(now, Schedule(next_read_at=later(22 * 60)), PLAIN) > now  # not yet due
    # asleep at that list: the module never asks read_due_at (the car is not online); it plans a retry
    retry = P.plan_retry(now, read_due)
    assert retry.next_poll_at == now + timedelta(seconds=600) and retry.next_read_at == read_due
    assert P.read_due_at(now, Schedule(next_read_at=read_due), PLAIN) <= now  # still online: read


def test_a_read_held_back_by_the_spacing_is_polled_when_it_is_allowed():
    plan = P.plan_without_read(NOW, later(-5), later(80))
    assert plan.next_poll_at == later(80) and plan.next_read_at == later(-5)


def test_a_failed_list_or_read_retries_after_600_seconds_and_keeps_the_read_time():
    plan = P.plan_retry(NOW, later(100))
    assert plan.next_poll_at == later(600) and plan.next_read_at == later(100)
    assert P.plan_retry(NOW, None).next_read_at is None


def test_a_wake_read_still_waits_for_the_failure_backoff_but_not_for_the_parked_suspension():
    assert due(Schedule(next_read_at=later(900), was_asleep=True)) == NOW  # the 21-minute rest: skipped
    assert due(Schedule(next_read_at=later(900), was_asleep=True, failures=2)) == later(900)  # a back-off: kept


def after(schedule, *, listed_asleep=False, attempted=False, failed=False, problem=None):
    return P.after_read(NOW, schedule, listed_asleep=listed_asleep, attempted=attempted, failed=failed,
                        problem=problem, activity=Activity.PARKED, spacing=PLAIN, busy_until=None)[0]


def test_a_read_that_made_no_request_keeps_the_wake_mark():
    woke = Schedule(was_asleep=True)
    assert after(woke, problem="login_needed").was_asleep is True  # no token: the car still has to be read
    assert after(woke, problem="rate_limited").was_asleep is True
    assert after(Schedule(), problem="login_needed").was_asleep is False
    assert after(woke, attempted=True).was_asleep is False  # a request was sent: the wake is dealt with
    assert after(Schedule(), listed_asleep=True).was_asleep is True


def test_times_in_a_saved_schedule_without_a_zone_are_utc():
    schedule = Schedule.from_dict({"next_read_at": "2026-06-10T10:45:00", "last_attempt": "2026-06-10T10:00:00"})
    assert schedule.next_read_at == later(15 * 60) and schedule.last_attempt == later(-30 * 60)
    assert schedule.sane(NOW, timedelta(days=1)) == schedule  # comparing with an aware `now` works
