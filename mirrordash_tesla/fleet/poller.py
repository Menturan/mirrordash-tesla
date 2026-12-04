"""When to ask Tesla, as pure decisions (no I/O, no clock of its own): the caller passes `now`.

Two kinds of request, with different rules:
- The vehicle LIST (`GET /api/1/vehicles`) says online/asleep/offline. It is believed to be free: it is not
  counted in the budget (Home Assistant's integration, TeslaMate and tesla-rs treat it so; Tesla's own docs
  are not explicit) and it does not keep the car awake. It is checked every LIST_INTERVAL.
- `vehicle_data` is billable and keeps the car awake: a Tesla falls asleep only after about 15 minutes
  without one. So after a read that finds the car parked there is no read for SUSPEND, which lets it sleep.

A read happens at once when the car has just woken (something happened) or when nothing is planned (the
first start ever); otherwise only when the car's next read is due. Two rules hold for every read, a wake
read included: it never comes sooner than the budget's spacing after the last attempt (whatever that attempt
answered), and after any failed read the wait doubles (a 5xx or a timeout may still have
reached the car and kept it awake), 10 minutes up to 2 hours.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..vehicle import Activity
from .schedule import Schedule

DRIVING_READ = 180  # seconds between vehicle_data reads while driving
CHARGING_READ = 600  # ... while charging
SUSPEND = 21 * 60  # no vehicle_data this long after a read that found the car parked: it can fall asleep
LIST_INTERVAL = 600  # how often the free list is checked while the car sleeps or reads are suspended, and the
# retry after a failed poll

FAILURE_WAIT = 600  # the wait after the first failed read; doubled for every one in a row
FAILURE_WAIT_MAX = 2 * 3600

Spacing = Callable[[float], float]  # base seconds -> seconds to wait, stretched when the budget runs ahead


@dataclass(frozen=True)
class Plan:
    next_read_at: datetime | None  # earliest next vehicle_data (None: nothing planned)
    next_poll_at: datetime  # when poll_if_due runs next (list first)


def _in(now: datetime, seconds: float) -> datetime:
    return now + timedelta(seconds=seconds)


def failure_wait(failures: int) -> float:
    """Seconds to wait after `failures` failed reads in a row: 600, 1200, 2400, 4800, then 7200."""
    return min(FAILURE_WAIT * 2 ** min(max(failures, 1) - 1, 10), FAILURE_WAIT_MAX)


def read_due_at(now: datetime, schedule: Schedule, spacing: Spacing) -> datetime:
    """When an online car may be read: now or earlier when due. A car that just woke (or nothing planned) is
    due at once, a read otherwise when planned; never before the spacing after the last attempt."""
    # a wake skips the parked suspension, not a failure's back-off (failures > 0 means next_read_at is one)
    planned = None if schedule.was_asleep and not schedule.failures else schedule.next_read_at
    gate = _in(schedule.last_attempt, spacing(DRIVING_READ)) if schedule.last_attempt else None
    return max((t for t in (planned, gate) if t), default=now)


def plan_after_read(now: datetime, activity: Activity, spacing: Spacing) -> Plan:
    """A vehicle_data read just succeeded and found `activity`."""
    if activity == Activity.DRIVING:
        due = _in(now, spacing(DRIVING_READ))
        return Plan(due, due)
    if activity == Activity.CHARGING:
        due = _in(now, spacing(CHARGING_READ))
        return Plan(due, due)
    due = _in(now, spacing(SUSPEND))  # parked or unknown: let it sleep
    return Plan(due, min(due, _in(now, LIST_INTERVAL)))


def plan_without_read(now: datetime, next_read_at: datetime | None, due: datetime | None = None) -> Plan:
    """The car is online but its read is not due yet (`due`, by default its next read)."""
    soon = _in(now, LIST_INTERVAL)
    due = due or next_read_at
    return Plan(next_read_at, min(due, soon) if due else soon)


def plan_retry(now: datetime, next_read_at: datetime | None) -> Plan:
    """The list failed, the car is asleep or offline, or a read failed: check the list again later."""
    return Plan(next_read_at, _in(now, LIST_INTERVAL))


def plan_after_failure(now: datetime, failures: int, busy_until: datetime | None) -> Plan:
    """A read failed: wait longer after each one in a row; a 429's Retry-After wins if longer."""
    due = max(_in(now, failure_wait(failures)), busy_until or now)
    return Plan(due, _in(now, LIST_INTERVAL))


def after_read(now: datetime, schedule: Schedule, *, listed_asleep: bool, attempted: bool, failed: bool,
               problem: str | None, activity: Activity, spacing: Spacing,
               busy_until: datetime | None) -> tuple[Schedule, Plan]:
    """The schedule and plan after the source's read. Only the list saying asleep marks a wake (a 408 does not)."""
    # an online car that was not even asked (no token, rate limited) is still as woken as it was
    was_asleep = listed_asleep or (schedule.was_asleep and not attempted)
    schedule = Schedule(schedule.next_read_at, now if attempted else schedule.last_attempt, was_asleep,
                        schedule.failures)
    if failed:
        failures = schedule.failures + 1
        return Schedule(schedule.next_read_at, schedule.last_attempt, False, failures), \
            plan_after_failure(now, failures, busy_until)
    if listed_asleep or problem:
        return schedule, plan_retry(now, schedule.next_read_at)
    return Schedule(schedule.next_read_at, schedule.last_attempt, False, 0), plan_after_read(now, activity, spacing)
