"""When to ask Tesla, as pure decisions (no I/O, no clock of its own): the caller passes `now`.

Two kinds of request, with different rules:
- The vehicle LIST (`GET /api/1/vehicles`) says online/asleep/offline. It is believed to be free: it is not
  counted in the budget (Home Assistant's integration, TeslaMate and tesla-rs treat it so; Tesla's own docs
  are not explicit) and it does not keep the car awake. It is checked every LIST_INTERVAL.
- `vehicle_data` is billable and keeps the car awake: a Tesla falls asleep only after about 15 minutes
  without one. So after a read that finds the car parked there is no read for SUSPEND, which lets it sleep.

A read happens at once when the car has just woken (something happened), or when nothing was read since
the module started; otherwise only when the car's next read is due.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..vehicle import Activity

DRIVING_READ = 180  # seconds between vehicle_data reads while driving
CHARGING_READ = 600  # ... while charging
SUSPEND = 21 * 60  # no vehicle_data this long after a read that found the car parked: it can fall asleep
LIST_INTERVAL = 600  # how often the free list is checked while the car sleeps or reads are suspended, and the
# retry after a failed poll

Spacing = Callable[[float], float]  # base seconds -> seconds to wait, stretched when the budget runs ahead


@dataclass(frozen=True)
class Plan:
    next_read_at: datetime | None  # earliest next vehicle_data (None: nothing planned)
    next_poll_at: datetime  # when poll_if_due runs next (list first)


def _in(now: datetime, seconds: float) -> datetime:
    return now + timedelta(seconds=seconds)


def should_read(now: datetime, *, was_asleep: bool, has_read: bool, next_read_at: datetime | None) -> bool:
    """The car is online. Read if it just woke, if nothing was read since start, or if the next read is due."""
    return was_asleep or not has_read or next_read_at is None or now >= next_read_at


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


def plan_without_read(now: datetime, next_read_at: datetime | None) -> Plan:
    """The car is online but its next read is not due yet."""
    soon = _in(now, LIST_INTERVAL)
    return Plan(next_read_at, min(next_read_at, soon) if next_read_at else soon)


def plan_retry(now: datetime, next_read_at: datetime | None) -> Plan:
    """The list failed, the car is asleep or offline, or a read failed: check the list again later."""
    return Plan(next_read_at, _in(now, LIST_INTERVAL))
