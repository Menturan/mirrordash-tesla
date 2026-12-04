"""The last known car state (and when the Fleet source may ask again) in data_dir/state.json, so a restart
shows last known values. Written whole or not at all."""

import json
import os
from dataclasses import asdict
from datetime import datetime

from .vehicle import Activity, Tires, VehicleState

STORE_FILE = "state.json"
_DATETIMES = ("updated_at", "asleep_since")


def _dt(text) -> datetime | None:
    try:
        return datetime.fromisoformat(text) if text else None
    except (TypeError, ValueError):
        return None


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
        fields[key] = _dt(fields.get(key))
    return VehicleState(**fields)


class StateStore:
    def __init__(self, data_dir: str | None):
        self.path = os.path.join(data_dir, STORE_FILE) if data_dir else None

    def load(self) -> tuple[VehicleState | None, datetime | None]:
        """(state, next_poll_at), each None when not saved or the file is broken."""
        if not self.path:
            return None, None
        try:
            with open(self.path, encoding="utf-8") as file:
                data = json.load(file)
            return from_dict(data["state"]), _dt(data.get("next_poll_at"))
        except (OSError, ValueError, KeyError, TypeError):
            return None, None

    def save(self, state: VehicleState | None, next_poll_at: datetime | None) -> None:
        if not self.path or state is None:
            return
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as file:
                json.dump({"state": to_dict(state),
                           "next_poll_at": next_poll_at.isoformat() if next_poll_at else None}, file)
            os.replace(tmp, self.path)
        except OSError:
            pass  # the card still works this time; it just can't remember
