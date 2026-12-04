"""Deciding which car to show and what to keep of the last known values. Pure functions, no I/O."""

from dataclasses import fields as dataclass_fields
from dataclasses import replace

from .vehicle import Activity, Tires, VehicleState

# Charging figures are momentary: after a sleep they would claim the car still charges.
CHARGING_FIGURES = ("charging_power_kw", "charge_rate_km_per_h", "minutes_to_full", "full_at")


def merge_asleep(new: VehicleState, previous: VehicleState | None) -> VehicleState:
    """A sleeping car keeps its last known values: whatever the source left empty comes from the previous state
    (Home Assistant marks values unavailable while the car sleeps). Charging figures are never carried over."""
    if previous is None or new.activity != Activity.ASLEEP:
        return new
    values = {f.name: getattr(previous, f.name) for f in dataclass_fields(VehicleState)
              if getattr(new, f.name) is None
              and f.name not in ("tires", "asleep_since", "open_parts", *CHARGING_FIGURES)}
    tires = Tires(*(n if n is not None else p for n, p in zip(
        (new.tires.front_left, new.tires.front_right, new.tires.rear_left, new.tires.rear_right),
        (previous.tires.front_left, previous.tires.front_right, previous.tires.rear_left, previous.tires.rear_right),
        strict=True)))
    return replace(new, **values, tires=tires, open_parts=new.open_parts or previous.open_parts,
                   charging_power_kw=None, charge_rate_km_per_h=None, minutes_to_full=None, full_at=None)


def pick_vehicle(vehicles: list[dict], wanted: str) -> dict | None:
    """The car whose VIN or name is `wanted` (case-insensitive); the first one when nothing is wanted."""
    wanted = wanted.strip().lower()
    if not wanted:
        return vehicles[0] if vehicles else None
    for vehicle in vehicles:
        if wanted in ((vehicle.get("vin") or "").lower(), (vehicle.get("display_name") or "").lower()):
            return vehicle
    return None
