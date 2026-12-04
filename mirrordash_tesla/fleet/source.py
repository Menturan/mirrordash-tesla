"""Reading the car from the Fleet API without ever waking it.

list_vehicles says online/asleep/offline without waking the car; vehicle_data on a sleeping car WOULD wake it,
so read() asks only when the list says "online". The list is believed to be free (Home Assistant's
integration, TeslaMate and tesla-rs treat it so; Tesla's docs are not explicit) and does not keep the car
awake, so it is NOT counted. Only vehicle_data counts toward Tesla's monthly bill: on_request() is called once
per vehicle_data request that got any answer below 500 (a 408 included; a timeout or a 5xx isn't). When to
call either is decided in poller.py.
"""

import re
from dataclasses import replace
from datetime import datetime, timedelta

from ..units import KM_PER_MILE
from ..vehicle import Activity, Tires, VehicleState
from .auth import AUDIENCE_EU, now_utc

MAX_WAIT = 3600  # seconds at most that a 429's Retry-After stops the calls
DEFAULT_WAIT = 300  # a 429 without a usable Retry-After
ENDPOINTS = "charge_state;climate_state;vehicle_state;drive_state"  # no location_data: no location is read


def is_billable(error: str | None) -> bool:
    """Did Tesla answer with a status below 500? fetch_json's errors: "offline" (no answer), "http <code>",
    "rejected" (401/403), "invalid" (a 2xx that isn't JSON)."""
    if error == "offline":
        return False
    match = re.fullmatch(r"http (\d+)", error or "")
    return not (match and int(match.group(1)) >= 500)


def _km(miles) -> float | None:
    return None if miles is None else round(miles * KM_PER_MILE, 1)


def asleep_state(previous: VehicleState | None, now: datetime) -> VehicleState:
    """The last known values, marked asleep; asleep_since stays the first time it was seen asleep."""
    previous = previous or VehicleState()
    since = previous.asleep_since if previous.activity == Activity.ASLEEP and previous.asleep_since else now
    return replace(previous, activity=Activity.ASLEEP, asleep_since=since)


def to_state(data: dict, previous: VehicleState | None, now: datetime) -> VehicleState:
    """Tesla's vehicle_data "response" as a VehicleState (metric). Missing blocks and fields become None."""
    charge, climate = data.get("charge_state") or {}, data.get("climate_state") or {}
    vehicle, drive = data.get("vehicle_state") or {}, data.get("drive_state") or {}
    if drive.get("shift_state") in ("D", "R", "N"):
        activity = Activity.DRIVING
    elif charge.get("charging_state") in ("Charging", "Starting"):
        activity = Activity.CHARGING
    else:
        activity = Activity.PARKED
    charging = activity == Activity.CHARGING  # Tesla reports 0 for these when not charging: not worth showing
    open_parts = tuple(part for part, keys in (
        ("doors", ("df", "dr", "pf", "pr")), ("windows", ("fd_window", "fp_window", "rd_window", "rp_window")),
        ("trunk", ("rt",)), ("frunk", ("ft",))) if any(vehicle.get(k) for k in keys))
    version = vehicle.get("car_version")
    minutes = charge.get("minutes_to_full_charge") if charging else None
    return VehicleState(
        activity=activity,
        name=data.get("display_name") or vehicle.get("vehicle_name") or (previous.name if previous else None),
        battery_level=charge.get("battery_level"),
        range_km=_km(charge.get("battery_range")),
        charge_limit=charge.get("charge_limit_soc"),
        charging_power_kw=charge.get("charger_power") if charging else None,
        charge_rate_km_per_h=_km(charge.get("charge_rate")) if charging else None,
        minutes_to_full=minutes,
        full_at=None if minutes is None else now + timedelta(minutes=minutes),
        locked=vehicle.get("locked"),
        open_parts=open_parts,
        inside_temp_c=climate.get("inside_temp"),
        outside_temp_c=climate.get("outside_temp"),
        climate_on=climate.get("is_climate_on"),
        sentry_on=vehicle.get("sentry_mode"),
        odometer_km=_km(vehicle.get("odometer")),
        software_version=version.split()[0] if version else None,  # "2025.20.7 abc123": the hash is noise
        tires=Tires(vehicle.get("tpms_pressure_fl"), vehicle.get("tpms_pressure_fr"),
                    vehicle.get("tpms_pressure_rl"), vehicle.get("tpms_pressure_rr")),
        updated_at=now,
    )


class TeslaSource:
    def __init__(self, fetch_json, get_token, audience: str = AUDIENCE_EU, on_request=None,
                 on_unauthorized=None, clock=now_utc):
        """get_token: async () -> (token, problem), e.g. TeslaAuth.access_token."""
        self.fetch_json, self.get_token, self.audience = fetch_json, get_token, audience
        self.on_request, self.on_unauthorized, self.clock = on_request, on_unauthorized, clock
        self.busy_until: datetime | None = None  # after a 429: no calls till then
        self.problem: str | None = None  # of the last call: "login_needed", "unavailable", "rate_limited"
        self.attempted = False  # the last read() sent a vehicle_data request (whatever it answered)
        self.failed = False  # ... and it failed, however (a 5xx or a timeout may still have reached the car)

    async def _get(self, path: str, billable: bool = False, **params):
        """(data, error), or (None, "no_token") with self.problem set when there is no token. Only a
        `billable` call (vehicle_data) is counted."""
        token, problem = await self.get_token()
        if not token:
            self.problem = problem
            return None, "no_token"
        answer = await self.fetch_json(f"{self.audience}{path}", headers={"Authorization": f"Bearer {token}"},
                                       params=params or None, max_age=0)
        data, error = answer
        if billable and is_billable(error) and self.on_request:
            self.on_request()
        if error == "rejected" and self.on_unauthorized:
            self.on_unauthorized()
        if error == "http 429":
            after = (getattr(answer, "headers", None) or {}).get("Retry-After", "")
            wait = min(int(after) if after.isascii() and after.isdigit() else DEFAULT_WAIT, MAX_WAIT)
            self.busy_until = self.clock() + timedelta(seconds=wait)
        # on an error fetch_json's data is the last good answer: not this call's, so never use it
        return (None if error else data), error

    def _is_busy(self) -> bool:
        return self.busy_until is not None and self.clock() < self.busy_until

    def _set_problem(self, error: str | None) -> None:
        self.problem = (None if not error else "rate_limited" if error == "http 429"
                        else "login_needed" if error == "rejected" else "unavailable")

    async def list_vehicles(self) -> list[dict] | None:
        """[{id, vin, display_name, state}], or None with self.problem set. Free: not counted."""
        if self._is_busy():
            self.problem = "rate_limited"
            return None
        data, error = await self._get("/api/1/vehicles")
        if error == "no_token":
            return None
        self._set_problem(error)
        if not data:
            return None
        items = data.get("response") if isinstance(data, dict) else None
        if not isinstance(items, list):  # not Tesla's answer: a problem, not a crash
            self.problem = "unavailable"
            return None
        return [{k: v.get(k) for k in ("id", "vin", "display_name", "state")} for v in items if isinstance(v, dict)]

    async def read(self, vehicle: dict, previous: VehicleState | None) -> VehicleState | None:
        """The car's state; on any problem the previous one, None when there is none (self.problem says why). Asks vehicle_data only
        when the car is online: that call on a sleeping car would wake it and drain the battery."""
        now = self.clock()
        self.attempted = self.failed = False
        if vehicle.get("state") != "online":
            self.problem = None
            return asleep_state(previous, now)
        if self._is_busy():
            self.problem = "rate_limited"
            return previous
        data, error = await self._get(f"/api/1/vehicles/{vehicle['id']}/vehicle_data", billable=True,
                                    endpoints=ENDPOINTS)
        now = self.clock()  # the answer's moment: the fetch (or a token refresh) may have waited for the screen
        self.attempted = error != "no_token"
        self.failed = self.attempted and bool(error)
        if error == "http 408":  # it fell asleep between the list and this call
            self.problem = None
            return asleep_state(previous, now)
        if error == "no_token":
            return previous
        self._set_problem(error)
        if error or not data:
            return previous
        state = to_state(data.get("response") or {}, previous, now)
        return state if state.name or not vehicle.get("display_name") else replace(state, name=vehicle["display_name"])
