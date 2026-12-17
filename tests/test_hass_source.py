from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from mirrordash_tesla.hass.source import fetch_state, to_state
from mirrordash_tesla.vehicle import Activity, VehicleState

# Fixed default moment: 2026-06-10 10:30 in Stockholm (08:30 UTC).
NOW = datetime(2026, 6, 10, 10, 30, tzinfo=ZoneInfo("Europe/Stockholm"))
UPDATED = "2026-06-10T08:20:00+00:00"
P = "my_tesla"


def ent(entity_id, state, unit=None, updated=UPDATED, **attributes):
    if unit:
        attributes["unit_of_measurement"] = unit
    return {"entity_id": entity_id, "state": state, "attributes": attributes, "last_updated": updated}


def car(**overrides):
    """A parked, awake car in metric units; overrides replace an entity by 'domain.suffix'."""
    entities = {
        "binary_sensor.status": ent(f"binary_sensor.{P}_status", "on"),
        "sensor.battery_level": ent(f"sensor.{P}_battery_level", "76", "%"),
        "sensor.battery_range": ent(f"sensor.{P}_battery_range", "310.4", "km"),
        "number.charge_limit": ent(f"number.{P}_charge_limit", "80", "%"),
        "sensor.odometer": ent(f"sensor.{P}_odometer", "42000.4", "km"),
        "lock.lock": ent(f"lock.{P}_lock", "locked"),
        "switch.sentry_mode": ent(f"switch.{P}_sentry_mode", "off"),
        "climate.climate": ent(f"climate.{P}_climate", "off"),
        "sensor.inside_temperature": ent(f"sensor.{P}_inside_temperature", "21.5", "°C"),
        "sensor.outside_temperature": ent(f"sensor.{P}_outside_temperature", "14", "°C"),
        "update.update": ent(f"update.{P}_update", "off", installed_version="2025.44.1"),
        "sensor.charging": ent(f"sensor.{P}_charging", "disconnected"),
    }
    entities.update(overrides)
    return list(entities.values())


def read(states, previous=None):
    return to_state(states, P, previous, NOW)


def test_parked_car_maps_everything():
    state, problem = read(car())
    assert problem is None
    assert state.activity is Activity.PARKED
    assert (state.battery_level, state.range_km, state.charge_limit) == (76, 310.4, 80)
    assert state.odometer_km == 42000.4
    assert state.locked is True and state.sentry_on is False and state.climate_on is False
    assert (state.inside_temp_c, state.outside_temp_c) == (21.5, 14)
    assert state.software_version == "2025.44.1"
    assert state.open_parts == ()
    assert state.updated_at == datetime(2026, 6, 10, 8, 20, tzinfo=UTC)
    assert state.asleep_since is None


def test_updated_at_is_the_latest_of_the_used_entities():
    newer = ent(f"sensor.{P}_battery_level", "76", "%", updated="2026-06-10T08:29:30+00:00")
    other_car = ent("sensor.other_battery_level", "10", "%", updated="2026-06-10T09:59:00+00:00")
    state, _ = read(car(**{"sensor.battery_level": newer}) + [other_car])
    assert state.updated_at == datetime(2026, 6, 10, 8, 29, 30, tzinfo=UTC)


def test_imperial_units_are_converted_to_metric():
    state, _ = read(car(**{
        "sensor.battery_range": ent(f"sensor.{P}_battery_range", "200", "mi"),
        "sensor.odometer": ent(f"sensor.{P}_odometer", "1000", "mi"),
        "sensor.inside_temperature": ent(f"sensor.{P}_inside_temperature", "70", "°F"),
        "sensor.outside_temperature": ent(f"sensor.{P}_outside_temperature", "32", "°F"),
        "sensor.tire_pressure_front_left": ent(f"sensor.{P}_tire_pressure_front_left", "42", "psi"),
        "sensor.tire_pressure_front_right": ent(f"sensor.{P}_tire_pressure_front_right", "2.9", "bar"),
        "sensor.tire_pressure_rear_left": ent(f"sensor.{P}_tire_pressure_rear_left", "290", "kPa"),
    }))
    assert state.range_km == pytest.approx(321.869, abs=0.01)
    assert state.odometer_km == pytest.approx(1609.344)
    assert state.inside_temp_c == pytest.approx(21.11, abs=0.01)
    assert state.outside_temp_c == pytest.approx(0)
    assert state.tires.front_left == pytest.approx(2.896, abs=0.001)
    assert state.tires.front_right == 2.9
    assert state.tires.rear_left == 2.9
    assert state.tires.rear_right is None


def test_charging_values_and_minutes_to_full_from_the_clock():
    state, _ = read(car(**{
        "sensor.charging": ent(f"sensor.{P}_charging", "charging"),
        "sensor.charger_power": ent(f"sensor.{P}_charger_power", "11000", "W"),
        "sensor.charge_rate": ent(f"sensor.{P}_charge_rate", "30", "mi/h"),
        "sensor.time_to_full_charge": ent(f"sensor.{P}_time_to_full_charge", "2026-06-10T09:45:00+00:00"),
    }))
    assert state.activity is Activity.CHARGING
    assert state.charging_power_kw == 11
    assert state.charge_rate_km_per_h == pytest.approx(48.28, abs=0.01)
    assert state.minutes_to_full == 75  # 08:30 UTC now, done 09:45 UTC


def test_time_to_full_in_the_past_is_zero():
    state, _ = read(car(**{"sensor.time_to_full_charge": ent(f"sensor.{P}_time_to_full_charge", "2026-06-10T08:00:00+00:00"),
                           "sensor.charging": ent(f"sensor.{P}_charging", "charging")}))
    assert state.minutes_to_full == 0


def test_driving_by_shift_state():
    state, _ = read(car(**{"sensor.shift_state": ent(f"sensor.{P}_shift_state", "d")}))
    assert state.activity is Activity.DRIVING
    state, _ = read(car(**{"sensor.shift_state": ent(f"sensor.{P}_shift_state", "p")}))
    assert state.activity is Activity.PARKED


def test_unlocked_and_open_parts():
    state, _ = read(car(**{
        "lock.lock": ent(f"lock.{P}_lock", "unlocked"),
        "binary_sensor.front_driver_door": ent(f"binary_sensor.{P}_front_driver_door", "on"),
        "binary_sensor.rear_driver_window": ent(f"binary_sensor.{P}_rear_driver_window", "off"),
        "cover.windows": ent(f"cover.{P}_windows", "open"),
        "cover.frunk": ent(f"cover.{P}_frunk", "open"),
        "cover.trunk": ent(f"cover.{P}_trunk", "closed"),
        "climate.climate": ent(f"climate.{P}_climate", "heat_cool"),
        "switch.sentry_mode": ent(f"switch.{P}_sentry_mode", "on"),
    }))
    assert state.locked is False
    assert state.open_parts == ("doors", "windows", "frunk")
    assert state.climate_on is True and state.sentry_on is True


def test_unavailable_values_are_unknown_not_zero():
    state, _ = read(car(**{"sensor.battery_range": ent(f"sensor.{P}_battery_range", "unavailable", "km")}))
    assert state.range_km is None


def test_asleep_from_status_sensor_keeps_asleep_since():
    asleep = car(**{"binary_sensor.status": ent(f"binary_sensor.{P}_status", "off")})
    first, _ = read(asleep)
    assert first.activity is Activity.ASLEEP and first.asleep_since == NOW
    assert first.battery_level == 76  # last known values stay
    later = datetime(2026, 6, 10, 12, 0, tzinfo=ZoneInfo("Europe/Stockholm"))
    second, _ = to_state(asleep, P, first, later)
    assert second.asleep_since == NOW


def test_awake_again_clears_asleep_since():
    previous = replace(VehicleState(), activity=Activity.ASLEEP, asleep_since=NOW)
    state, _ = read(car(), previous)
    assert state.asleep_since is None


def test_asleep_when_battery_unavailable_and_no_status_sensor():
    states = [ent(f"sensor.{P}_battery_level", "unavailable", "%")]
    state, _ = read(states)
    assert state.activity is Activity.ASLEEP


def test_no_entities_suggests_candidate_prefixes():
    states = car() + [ent("sensor.model_y_battery_level", "50", "%"), ent("sensor.light_power", "3")]
    state, problem = to_state(states, "mytesla", None, NOW)
    assert state is None
    assert problem.key == "no_entities"
    assert problem.candidates == ("model_y", "my_tesla")


def test_prefix_does_not_match_a_longer_name():
    state, problem = to_state(car(), "my", None, NOW)
    assert state is None and problem.key == "no_entities"


def test_answer_that_is_not_a_list():
    assert to_state({"message": "x"}, P, None, NOW)[1].key == "invalid"


@pytest.mark.asyncio
async def test_fetch_state_sends_bearer_token_once():
    fetch_json = AsyncMock(return_value=(car(), None))
    state, problem = await fetch_state(fetch_json, "http://ha.local:8123/", "tok", P, None, lambda: NOW)
    assert problem is None and state.battery_level == 76
    fetch_json.assert_awaited_once()
    args, kwargs = fetch_json.call_args
    assert args[0] == "http://ha.local:8123/api/states"
    assert kwargs["headers"] == {"Authorization": "Bearer tok"}


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["rejected", "offline"])
async def test_fetch_state_passes_errors_on(error):
    fetch_json = AsyncMock(return_value=(None, error))
    state, problem = await fetch_state(fetch_json, "http://ha", "tok", P, None, lambda: NOW)
    assert state is None and problem.key == error


def test_charging_figures_only_while_charging():
    figures = {
        "sensor.charger_power": ent(f"sensor.{P}_charger_power", "0", "kW"),
        "sensor.charge_rate": ent(f"sensor.{P}_charge_rate", "0", "km/h"),
        "sensor.time_to_full_charge": ent(f"sensor.{P}_time_to_full_charge", "2026-06-10T09:00:00+00:00"),
    }
    state, _ = read(car(**figures))  # parked: Home Assistant reports zeros and stale times
    assert state.activity is Activity.PARKED
    assert (state.charging_power_kw, state.charge_rate_km_per_h, state.minutes_to_full, state.full_at) == (None,) * 4
    charging = ent(f"sensor.{P}_charging", "charging")
    state, _ = read(car(**{**figures, "sensor.charging": charging}))
    assert state.activity is Activity.CHARGING and state.charging_power_kw == 0
    assert state.minutes_to_full == 30 and state.full_at == NOW + timedelta(minutes=30)


def ttf(text):
    return {"sensor.charging": ent(f"sensor.{P}_charging", "charging"),
            "sensor.time_to_full_charge": ent(f"sensor.{P}_time_to_full_charge", text)}


@pytest.mark.parametrize("done, shown", [("2026-06-10T09:45:20+00:00", (9, 45)), ("2026-06-10T09:45:40+00:00", (9, 46)),
                                         ("2026-06-10T11:45:00+02:00", (9, 45))])
def test_the_full_time_is_homes_own_timestamp_rounded_to_the_minute(done, shown):
    state, _ = read(car(**ttf(done)))
    assert state.full_at == datetime(2026, 6, 10, *shown, tzinfo=UTC)
    assert state.minutes_to_full == 75 + (shown[1] - 45)


def test_the_full_time_does_not_move_with_the_clock():
    states = car(**ttf("2026-06-10T09:45:20+00:00"))
    first, _ = to_state(states, P, None, NOW)
    later, _ = to_state(states, P, None, NOW + timedelta(seconds=30))
    assert first.full_at == later.full_at == datetime(2026, 6, 10, 9, 45, tzinfo=UTC)


def test_updated_at_never_lies_in_the_future():
    future = ent(f"sensor.{P}_battery_level", "76", "%", updated="2026-06-10T09:00:00+00:00")  # NOW is 08:30 UTC
    state, _ = read(car(**{"sensor.battery_level": future}))
    assert state.updated_at == NOW.astimezone(UTC)


@pytest.mark.parametrize("status", ["unavailable", "unknown"])
def test_a_car_home_assistant_has_lost_is_a_problem_not_an_empty_parked_car(status):
    states = car(**{"binary_sensor.status": ent(f"binary_sensor.{P}_status", status),
                    "sensor.battery_level": ent(f"sensor.{P}_battery_level", "unavailable", "%")})
    state, problem = read(states)
    assert state is None and problem.key == "car_unavailable"


def test_an_unavailable_status_with_a_known_battery_keeps_the_previous_activity_or_is_unknown():
    states = car(**{"binary_sensor.status": ent(f"binary_sensor.{P}_status", "unavailable")})
    state, problem = read(states)
    assert problem is None and state.activity is Activity.UNKNOWN and state.battery_level == 76
    parked, _ = read(car())
    again, _ = read(states, parked)
    assert again.activity is Activity.PARKED


def test_home_assistant_restarting_mid_charge_keeps_charging_but_invents_no_figures():
    charging, _ = read(car(**{
        "sensor.charging": ent(f"sensor.{P}_charging", "charging"),
        "sensor.charger_power": ent(f"sensor.{P}_charger_power", "7.2", "kW"),
        "sensor.charge_rate": ent(f"sensor.{P}_charge_rate", "23.6", "km/h"),
        "sensor.time_to_full_charge": ent(f"sensor.{P}_time_to_full_charge", "2026-06-10T10:40:00+00:00")}))
    assert charging.activity is Activity.CHARGING and charging.full_at is not None
    back = car(**{"binary_sensor.status": ent(f"binary_sensor.{P}_status", "unavailable"),
                  "sensor.charging": ent(f"sensor.{P}_charging", "unavailable"),
                  "sensor.charger_power": ent(f"sensor.{P}_charger_power", "unavailable", "kW"),
                  "sensor.charge_rate": ent(f"sensor.{P}_charge_rate", "unavailable", "km/h"),
                  "sensor.time_to_full_charge": ent(f"sensor.{P}_time_to_full_charge", "unavailable")})
    state, problem = read(back, charging)
    assert problem is None and state.activity is Activity.CHARGING and state.battery_level == 76
    assert (state.charging_power_kw, state.charge_rate_km_per_h, state.minutes_to_full, state.full_at) == (None,) * 4


def test_an_unavailable_charging_sensor_alone_also_keeps_the_previous_activity():
    charging, _ = read(car(**{"sensor.charging": ent(f"sensor.{P}_charging", "charging")}))
    state, _ = read(car(**{"sensor.charging": ent(f"sensor.{P}_charging", "unknown")}), charging)
    assert state.activity is Activity.CHARGING


def test_an_empty_prefix_uses_the_only_car():
    state, problem = to_state(car(), "", None, NOW)
    assert problem is None and state.battery_level is not None


def test_an_empty_prefix_without_a_car_is_no_entities_without_candidates():
    state, problem = to_state([ent("sensor.light_power", "3")], "  ", None, NOW)
    assert state is None and problem.key == "no_entities" and problem.candidates == ()


def test_an_empty_prefix_with_several_cars_lists_them():
    state, problem = to_state(car() + [ent("sensor.model_y_battery_level", "50", "%")], "", None, NOW)
    assert state is None and problem.key == "several_cars" and problem.candidates == ("model_y", "my_tesla")


def test_a_typed_prefix_still_works_with_several_cars():
    state, problem = to_state(car() + [ent("sensor.model_y_battery_level", "50", "%")], P, None, NOW)
    assert problem is None and state is not None
