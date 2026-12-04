"""The last known car state (and when the Fleet source may ask again) in data_dir/state.json, so a restart
shows last known values. Written whole or not at all."""

import os
from dataclasses import asdict
from datetime import datetime

from . import jsonfile
from .fleet.schedule import Schedule, parse_time
from .vehicle import Activity, Tires, VehicleState

STORE_FILE = "state.json"
_DATETIMES = ("updated_at", "asleep_since", "full_at")


def to_dict(state: VehicleState) -> dict:
    data = asdict(state)
    data["activity"] = state.activity.value
    data["open_parts"] = list(state.open_parts)
    for key in _DATETIMES:
        data[key] = getattr(state, key).isoformat() if getattr(state, key) else None
    return data


def from_dict(data: dict) -> VehicleState:
    fields = {k: v for k, v in data.items() if k in VehicleState.__dataclass_fields__}
    try:
        fields["activity"] = Activity(fields.get("activity", "unknown"))
    except ValueError:
        fields["activity"] = Activity.UNKNOWN
    fields["open_parts"] = tuple(fields.get("open_parts") or ())
    tires = fields.get("tires") or {}
    fields["tires"] = Tires(**{k: v for k, v in tires.items() if k in Tires.__dataclass_fields__}) \
        if isinstance(tires, dict) else Tires()
    for key in _DATETIMES:
        fields[key] = parse_time(fields.get(key))
    return VehicleState(**fields)


class StateStore:
    def __init__(self, data_dir: str | None):
        self.path = os.path.join(data_dir, STORE_FILE) if data_dir else None

    def load(self) -> tuple[VehicleState | None, datetime | None]:
        """(state, next_poll_at), each None when not saved or the file is broken."""
        data = jsonfile.load(self.path)
        try:
            state = from_dict(data["state"]) if isinstance(data.get("state"), dict) else None
        except (ValueError, KeyError, TypeError):
            state = None
        return state, parse_time(data.get("next_poll_at"))

    def load_schedule(self) -> Schedule:
        """The poller's schedule; the default (nothing planned: read at once) for a file without one."""
        return Schedule.from_dict(jsonfile.load(self.path).get("schedule"))

    def load_vehicle(self) -> tuple[str | None, str | None]:
        """(the car's VIN or id, the Car setting at the time): which car the saved state and schedule belong to.
        None for what is not saved (an older file)."""
        data = jsonfile.load(self.path)
        return tuple(v if isinstance(v, str) else None for v in (data.get("vehicle"), data.get("wanted")))

    def save(self, state: VehicleState | None, next_poll_at: datetime | None, schedule: Schedule | None = None,
             vehicle: str | None = None, wanted: str | None = None) -> None:
        if state is None and schedule is None:
            return
        jsonfile.save(self.path, {"state": to_dict(state) if state else None,
                                  "next_poll_at": next_poll_at.isoformat() if next_poll_at else None,
                                  "schedule": schedule.to_dict() if schedule else None, "vehicle": vehicle,
                                  "wanted": wanted})
