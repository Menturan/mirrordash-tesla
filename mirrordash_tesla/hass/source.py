"""Read the car from Home Assistant's REST API.

The owner gives the HA address, a long-lived token and, optionally, the entity prefix of the car (for example
"my_tesla"), as created by HA's Tesla Fleet or Teslemetry integration. One GET of /api/states gives every
entity; we keep those whose object id starts with the prefix. Without a prefix the only car is used.

HA builds entity ids from the entity's English NAME, not from the integration's key, so
"Battery level" becomes sensor.my_tesla_battery_level. The tables below are keyed by (domain, suffix) with
the suffix being that name in snake case (checked against tesla_fleet's strings.json; Teslemetry uses
the same names). HA may show values in the owner's units, so every number is converted from the entity's
unit_of_measurement to metric.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import ceil

from ..vehicle import Activity, Tires, VehicleState

NOT_A_VALUE = {"unavailable", "unknown", "none", ""}
DOORS = ("front_driver_door", "rear_driver_door", "front_passenger_door", "rear_passenger_door")
WINDOWS = ("front_driver_window", "front_passenger_window", "rear_driver_window", "rear_passenger_window")
DRIVING_SHIFTS = {"d", "r", "n"}  # tesla_fleet gives p/d/r/n


@dataclass(frozen=True)
class HassProblem:
    """Why the car couldn't be read. `key` is for the card's message; `candidates` for the settings hint."""

    key: str  # "rejected", "offline", "invalid", "no_entities", "several_cars", "car_unavailable", or fetch_json's own error
    candidates: tuple[str, ...] = ()  # prefixes that look like a Tesla (they have a "battery_level")


def _number(entity: dict | None) -> float | None:
    if not entity or str(entity.get("state", "")).lower() in NOT_A_VALUE:
        return None
    try:
        return float(entity["state"])
    except (ValueError, TypeError):
        return None


def _unit(entity: dict) -> str:
    return (entity.get("attributes") or {}).get("unit_of_measurement") or ""


def _km(entity: dict | None) -> float | None:
    value = _number(entity)
    if value is None:
        return None
    return value * 1.609344 if _unit(entity) in ("mi", "mile", "miles") else value


def _km_per_h(entity: dict | None) -> float | None:
    value = _number(entity)
    if value is None:
        return None
    return value * 1.609344 if _unit(entity) in ("mi/h", "mph") else value


def _celsius(entity: dict | None) -> float | None:
    value = _number(entity)
    if value is None:
        return None
    return (value - 32) * 5 / 9 if _unit(entity) == "°F" else value


def _bar(entity: dict | None) -> float | None:
    value = _number(entity)
    if value is None:
        return None
    factor = {"psi": 0.0689476, "kPa": 0.01, "Pa": 0.00001, "hPa": 0.001, "mbar": 0.001, "inHg": 0.0338639}
    return round(value * factor.get(_unit(entity), 1.0), 3)


def _kw(entity: dict | None) -> float | None:
    value = _number(entity)
    if value is None:
        return None
    return value / 1000 if _unit(entity) == "W" else value


def _is_on(entity: dict | None) -> bool | None:
    if not entity:
        return None
    state = str(entity.get("state", "")).lower()
    if state in ("on", "open", "opening", "unlocked"):
        return True
    if state in ("off", "closed", "closing", "locked"):
        return False
    return None


def _timestamp(text) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(text))  # Python 3.11+ reads a trailing "Z"
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def candidate_prefixes(states: list) -> tuple[str, ...]:
    """Prefixes of sensors named "..._battery_level": the likely cars, for the settings form to suggest."""
    found = set()
    for entity in states:
        domain, _, object_id = str(entity.get("entity_id", "")).partition(".")
        if domain == "sensor" and object_id.endswith("_battery_level") and len(object_id) > len("_battery_level"):
            found.add(object_id[: -len("_battery_level")])
    return tuple(sorted(found))


def _entities_of_car(states: list, prefix: str) -> dict[tuple[str, str], dict]:
    """{(domain, suffix): entity} for the entities of the car with this prefix."""
    start = prefix + "_"
    car = {}
    for entity in states:
        if not isinstance(entity, dict):
            continue
        domain, _, object_id = str(entity.get("entity_id", "")).partition(".")
        if object_id.startswith(start):
            car[(domain, object_id[len(start):])] = entity
    return car


def _open_parts(get) -> tuple[str, ...]:
    parts = []
    if any(_is_on(get("binary_sensor", name)) for name in DOORS):
        parts.append("doors")
    windows_open = any(_is_on(get("binary_sensor", name)) for name in WINDOWS)
    if windows_open or _is_on(get("cover", "windows")):
        parts.append("windows")
    if _is_on(get("cover", "trunk")):
        parts.append("trunk")
    if _is_on(get("cover", "frunk")):
        parts.append("frunk")
    return tuple(parts)


def _lost(entity: dict | None) -> bool:
    """The sensor is there but Home Assistant has no value for it (it is restarting, or lost the car)."""
    return entity is not None and str(entity.get("state", "")).lower() in NOT_A_VALUE


def _activity(get, battery_known: bool, previous: VehicleState | None = None) -> Activity:
    """Asleep wins: the "Status" connectivity sensor is off when the car sleeps or is offline. Without it,
    a car whose battery level is unavailable is taken as asleep too. When the Status or Charging sensor has no
    value while other values are back, nothing says what the car does: the previous activity stays (none: unknown)."""
    status = get("binary_sensor", "status")
    if status is not None and _is_on(status) is False:
        return Activity.ASLEEP
    if status is None and not battery_known:
        return Activity.ASLEEP
    shift = get("sensor", "shift_state")
    speed = _km_per_h(get("sensor", "speed"))
    if (shift and str(shift["state"]).lower() in DRIVING_SHIFTS) or (speed or 0) > 0:
        return Activity.DRIVING
    charging = get("sensor", "charging")
    if _lost(status) or _lost(charging):
        return previous.activity if previous else Activity.UNKNOWN
    if str((charging or {}).get("state", "")).lower() in ("charging", "starting"):
        return Activity.CHARGING
    return Activity.PARKED


def _full_at(entity: dict | None) -> datetime | None:
    """The "Time to full charge" sensor is a timestamp: when charging completes. It is Home Assistant's own
    time, rounded to the minute, never worked out from the clock, so it stays put between two reads."""
    if not entity or str(entity.get("state", "")).lower() in NOT_A_VALUE:
        return None
    done = _timestamp(entity["state"])
    if done is None:
        return None
    return (done.astimezone(UTC) + timedelta(seconds=30)).replace(second=0, microsecond=0)


def _car_lost(car: dict, battery: float | None) -> bool:
    """Home Assistant lost the car: its "Status" sensor is there but unavailable or unknown, and so is the
    battery level. (A sleeping car has status "off": that is not lost.)"""
    status = car.get(("binary_sensor", "status"))
    return (status is not None and str(status.get("state", "")).lower() in NOT_A_VALUE and battery is None)


def to_state(states_json, prefix: str, previous: VehicleState | None,
             now: datetime) -> tuple[VehicleState | None, HassProblem | None]:
    """Turn HA's /api/states answer into a VehicleState. `now` (aware) and `previous` keep it pure:
    `now` caps updated_at and gives asleep_since, which survives from the previous state."""
    if not isinstance(states_json, list):
        return None, HassProblem("invalid")
    prefix = prefix.strip().rstrip("_")
    if not prefix:  # none typed: the car is the only one HA has
        found = candidate_prefixes(states_json)
        if len(found) != 1:
            return None, HassProblem("several_cars" if found else "no_entities", found)
        prefix = found[0]
    car = _entities_of_car(states_json, prefix)
    # A too short prefix ("my") matches other things ("my_tesla_..." suffixes); a real car has one of these
    if ("sensor", "battery_level") not in car and ("binary_sensor", "status") not in car:
        return None, HassProblem("no_entities", candidate_prefixes(states_json))

    used: list[dict] = []

    def get(domain: str, suffix: str) -> dict | None:
        entity = car.get((domain, suffix))
        if entity is not None:
            used.append(entity)
        return entity

    battery = _number(get("sensor", "battery_level"))
    if _car_lost(car, battery):
        return None, HassProblem("car_unavailable")
    activity = _activity(get, battery is not None, previous)
    lock = _is_on(get("lock", "lock"))
    climate = get("climate", "climate")
    update = get("update", "update")
    asleep = activity is Activity.ASLEEP
    asleep_since = None
    if asleep:
        asleep_since = previous.asleep_since if previous and previous.asleep_since else now

    charge_limit = _number(get("number", "charge_limit"))
    charging = activity is Activity.CHARGING  # HA reports 0 (or an old time) for these otherwise
    full_at = _full_at(get("sensor", "time_to_full_charge")) if charging else None
    state = VehicleState(
        activity=activity,
        battery_level=None if battery is None else round(battery),
        range_km=_km(get("sensor", "battery_range")),
        charge_limit=None if charge_limit is None else round(charge_limit),
        charging_power_kw=_kw(get("sensor", "charger_power")) if charging else None,
        charge_rate_km_per_h=_km_per_h(get("sensor", "charge_rate")) if charging else None,
        minutes_to_full=None if full_at is None else max(ceil((full_at - now).total_seconds() / 60), 0),
        full_at=full_at,
        locked=None if lock is None else not lock,  # _is_on reads "unlocked" as on
        open_parts=_open_parts(get),
        inside_temp_c=_celsius(get("sensor", "inside_temperature")),
        outside_temp_c=_celsius(get("sensor", "outside_temperature")),
        climate_on=None if not climate or str(climate["state"]).lower() in NOT_A_VALUE
        else str(climate["state"]).lower() != "off",
        sentry_on=_is_on(get("switch", "sentry_mode")),
        odometer_km=_km(get("sensor", "odometer")),
        software_version=((update or {}).get("attributes") or {}).get("installed_version"),
        tires=Tires(*(_bar(get("sensor", f"tire_pressure_{corner}"))
                      for corner in ("front_left", "front_right", "rear_left", "rear_right"))),
        updated_at=_latest_update(used, now),
        asleep_since=asleep_since,
    )
    return state, None


def _latest_update(entities: list[dict], now: datetime) -> datetime | None:
    """When Home Assistant last updated any of the car's entities, but never later than now."""
    times = [t for t in (_timestamp(e.get("last_updated")) for e in entities if e.get("last_updated")) if t]
    return min(max(times), now).astimezone(UTC) if times else None


async def fetch_state(fetch_json, url: str, token: str, prefix: str, previous: VehicleState | None,
                      clock) -> tuple[VehicleState | None, HassProblem | None]:
    """One call to Home Assistant; (state, None) or (None, problem). `fetch_json` is the module's helper. `clock`
    is read after the answer: the mirror's fetch waits while the screen is off, possibly for hours."""
    data, error = await fetch_json(f"{url.rstrip('/')}/api/states",
                                   headers={"Authorization": f"Bearer {token}"}, timeout=10)
    if error:
        return None, HassProblem(error)
    return to_state(data, prefix, previous, clock())
