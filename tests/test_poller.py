"""The poll decisions are pure: they take `now` and give back times, so no fakes are needed."""

from datetime import timedelta

import pytest

from mirrordash_tesla.fleet import poller as P
from mirrordash_tesla.vehicle import Activity

from .fleet_helpers import NOW

PLAIN = lambda base: base  # no pacing pressure


def later(seconds):
    return NOW + timedelta(seconds=seconds)


def test_constants_are_the_specified_ones():
    assert (P.DRIVING_READ, P.CHARGING_READ, P.SUSPEND, P.LIST_INTERVAL) == (180, 600, 21 * 60, 600)


def test_a_car_that_just_woke_is_read_at_once_even_when_a_read_is_not_due():
    assert P.should_read(NOW, was_asleep=True, has_read=True, next_read_at=later(900))


def test_nothing_read_since_start_is_read_at_once():
    assert P.should_read(NOW, was_asleep=False, has_read=False, next_read_at=later(900))
    assert P.should_read(NOW, was_asleep=False, has_read=True, next_read_at=None)


def test_an_online_car_is_read_only_when_the_next_read_is_due():
    kwargs = {"was_asleep": False, "has_read": True}
    assert not P.should_read(NOW, next_read_at=later(1), **kwargs)
    assert P.should_read(NOW, next_read_at=NOW, **kwargs)
    assert P.should_read(NOW, next_read_at=later(-5), **kwargs)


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
    assert not P.should_read(now, was_asleep=False, has_read=True, next_read_at=later(22 * 60))  # not yet due
    # asleep at that list: the module never asks should_read (the car is not online); it plans a retry
    retry = P.plan_retry(now, read_due)
    assert retry.next_poll_at == now + timedelta(seconds=600) and retry.next_read_at == read_due
    assert P.should_read(now, was_asleep=False, has_read=True, next_read_at=read_due)  # still online: read


def test_a_failed_list_or_read_retries_after_600_seconds_and_keeps_the_read_time():
    plan = P.plan_retry(NOW, later(100))
    assert plan.next_poll_at == later(600) and plan.next_read_at == later(100)
    assert P.plan_retry(NOW, None).next_read_at is None
