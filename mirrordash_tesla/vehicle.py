"""What the card knows about the car: one shape that both sources (Fleet API, Home Assistant) fill in.

Every value is in metric units as the car reports them after conversion by the source: kilometres, °C, bar,
kW, minutes. The card converts distances to the owner's unit when it draws. None means "not known": the
source didn't give it, and the card leaves that field out.
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class Activity(StrEnum):
    """What the car is doing; it decides the status line and how often the Fleet source asks."""

    DRIVING = "driving"
    CHARGING = "charging"
    PARKED = "parked"  # awake, not driving, not charging
    ASLEEP = "asleep"  # asleep or offline: values are the last known ones
    UNKNOWN = "unknown"  # nothing heard yet


@dataclass(frozen=True)
class Tires:
    """Tyre pressures in bar."""

    front_left: float | None = None
    front_right: float | None = None
    rear_left: float | None = None
    rear_right: float | None = None


@dataclass(frozen=True)
class VehicleState:
    activity: Activity = Activity.UNKNOWN
    name: str | None = None  # the car's own name ("display_name")
    battery_level: int | None = None  # %
    range_km: float | None = None  # estimated range
    charge_limit: int | None = None  # %
    charging_power_kw: float | None = None
    charge_rate_km_per_h: float | None = None  # range added per hour while charging
    minutes_to_full: int | None = None  # to the charge limit, when it was read
    full_at: datetime | None = None  # when the charge limit is reached: read time + minutes_to_full (aware, UTC)
    locked: bool | None = None
    open_parts: tuple[str, ...] = ()  # "doors", "windows", "trunk", "frunk" that are open
    inside_temp_c: float | None = None
    outside_temp_c: float | None = None
    climate_on: bool | None = None
    sentry_on: bool | None = None
    odometer_km: float | None = None
    software_version: str | None = None
    tires: Tires = field(default_factory=Tires)
    updated_at: datetime | None = None  # when these values were read from the car (aware, UTC)
    asleep_since: datetime | None = None  # when the car was first seen asleep (aware, UTC)
