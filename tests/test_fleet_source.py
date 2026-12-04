from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from mirrordash_tesla.fleet import source as S
from mirrordash_tesla.vehicle import Activity, VehicleState
from tests.fleet_helpers import NOW, Answer, Clock, fetch

AUD = "https://fleet-api.prd.eu.vn.cloud.tesla.com"
CAR = {"id": 42, "vin": "V", "display_name": "Tess", "state": "online"}
DATA = {"response": {
    "display_name": "Tess",
    "charge_state": {"battery_level": 71, "battery_range": 100.0, "charge_limit_soc": 80, "charger_power": 11,
                     "charge_rate": 30.0, "minutes_to_full_charge": 45, "charging_state": "Charging"},
    "climate_state": {"inside_temp": 21.5, "outside_temp": 12.0, "is_climate_on": True},
    "vehicle_state": {"locked": True, "df": 0, "dr": 1, "pf": 0, "pr": 0, "fd_window": 0, "fp_window": 0,
                      "rd_window": 0, "rp_window": 0, "rt": 0, "ft": 1, "sentry_mode": False, "odometer": 1000.0,
                      "car_version": "2025.20.7 abc123", "tpms_pressure_fl": 2.9, "tpms_pressure_fr": 2.8,
                      "tpms_pressure_rl": 2.9, "tpms_pressure_rr": 3.0},
    "drive_state": {"shift_state": None}}}


def make(*answers, clock=None):
    f = fetch(*answers)
    token = AsyncMock(return_value=("tok", None))
    counter = MagicMock()
    return S.TeslaSource(f, token, AUD, on_request=counter, on_unauthorized=MagicMock(), clock=clock or Clock()), f, counter


def test_mapping_and_unit_conversions():
    s = S.to_state(DATA["response"], None, NOW)
    assert (s.activity, s.name, s.battery_level, s.charge_limit) == (Activity.CHARGING, "Tess", 71, 80)
    assert s.range_km == 160.9 and s.charge_rate_km_per_h == 48.3 and s.odometer_km == 1609.3
    assert s.charging_power_kw == 11 and s.minutes_to_full == 45
    assert s.open_parts == ("doors", "frunk") and s.locked is True and s.sentry_on is False
    assert (s.inside_temp_c, s.outside_temp_c, s.climate_on) == (21.5, 12.0, True)
    assert s.software_version == "2025.20.7"
    assert (s.tires.front_left, s.tires.rear_right) == (2.9, 3.0)
    assert s.updated_at == NOW and s.asleep_since is None


def test_activity_and_charging_values_dropped_when_not_charging():
    for shift, expected in (("D", Activity.DRIVING), ("R", Activity.DRIVING), ("N", Activity.DRIVING), ("P", Activity.CHARGING)):  # still plugged in
        data = {**DATA["response"], "drive_state": {"shift_state": shift}}
        assert S.to_state(data, None, NOW).activity == expected
    data = {**DATA["response"], "charge_state": {"charging_state": "Disconnected", "charger_power": 0, "minutes_to_full_charge": 0}}
    s = S.to_state(data, None, NOW)
    assert s.activity == Activity.PARKED and s.charging_power_kw is None and s.minutes_to_full is None


def test_missing_blocks_are_none():
    s = S.to_state({}, VehicleState(name="Old"), NOW)
    assert s.battery_level is None and s.range_km is None and s.software_version is None and s.name == "Old"


@pytest.mark.asyncio
async def test_asleep_car_makes_no_vehicle_data_call_and_keeps_first_sighting():
    clock = Clock()
    src, f, counter = make(clock=clock)
    known = S.to_state(DATA["response"], None, NOW)
    asleep = {**CAR, "state": "asleep"}
    first = await src.read(asleep, known)
    assert first.activity == Activity.ASLEEP and first.asleep_since == NOW and first.battery_level == 71
    clock.advance(3600)
    second = await src.read(asleep, first)
    assert second.asleep_since == NOW
    f.assert_not_called()
    counter.assert_not_called()


@pytest.mark.asyncio
async def test_online_read_asks_vehicle_data_without_location():
    src, f, counter = make(Answer(DATA))
    state = await src.read(CAR, None)
    assert state.battery_level == 71
    assert f.call_args.args[0] == f"{AUD}/api/1/vehicles/42/vehicle_data"
    assert f.call_args.kwargs["params"] == {"endpoints": "charge_state;climate_state;vehicle_state;drive_state"}
    assert f.call_args.kwargs["headers"] == {"Authorization": "Bearer tok"} and f.call_args.kwargs["max_age"] == 0
    counter.assert_called_once()


@pytest.mark.asyncio
async def test_408_means_asleep():
    src, _, counter = make(Answer(DATA, "http 408"))  # data would be the stale cache: ignored
    known = S.to_state(DATA["response"], None, NOW)
    state = await src.read(CAR, known)
    assert state.activity == Activity.ASLEEP and state.asleep_since == NOW and src.problem is None
    counter.assert_called_once()


@pytest.mark.asyncio
async def test_429_backs_off_with_retry_after_capped():
    clock = Clock()
    src, f, counter = make(Answer(None, "http 429", {"Retry-After": "120"}), Answer(DATA), clock=clock)
    prev = VehicleState(battery_level=5)
    assert await src.read(CAR, prev) is prev and src.problem == "rate_limited"
    clock.advance(119)
    assert await src.read(CAR, prev) is prev and f.await_count == 1  # still waiting: no call
    clock.advance(2)
    assert (await src.read(CAR, prev)).battery_level == 71 and src.problem is None
    assert counter.call_count == 2  # the 429 counted, the waiting didn't

    src2, _, _ = make(Answer(None, "http 429", {"Retry-After": "999999"}), clock=clock)
    await src2.read(CAR, None)
    assert src2.busy_until == clock.now + timedelta(seconds=3600)


@pytest.mark.asyncio
async def test_429_without_header_uses_default_wait():
    src, _, _ = make(Answer(None, "http 429"))
    await src.read(CAR, None)
    assert src.busy_until == NOW + timedelta(seconds=S.DEFAULT_WAIT)


@pytest.mark.parametrize("error,billable", [(None, True), ("http 408", True), ("http 429", True), ("rejected", True),
                                            ("http 404", True), ("invalid", True), ("http 500", False),
                                            ("http 503", False), ("offline", False)])
def test_is_billable(error, billable):
    assert S.is_billable(error) is billable


@pytest.mark.asyncio
async def test_billing_counted_per_request():
    src, _, counter = make(Answer(None, "http 503"), Answer(None, "offline"), Answer(DATA, None))
    prev = VehicleState(battery_level=9)
    assert await src.read(CAR, prev) is prev and src.problem == "unavailable"
    assert await src.read(CAR, prev) is prev
    counter.assert_not_called()
    await src.read(CAR, prev)
    counter.assert_called_once()


@pytest.mark.asyncio
async def test_list_vehicles_and_unauthorized():
    src, f, counter = make(Answer({"response": [{**CAR, "extra": 1}]}), Answer(None, "rejected"))
    assert await src.list_vehicles() == [CAR]
    assert f.call_args.args[0] == f"{AUD}/api/1/vehicles"
    assert await src.list_vehicles() is None and src.problem == "login_needed"
    src.on_unauthorized.assert_called_once()
    counter.assert_not_called()  # the list is free


@pytest.mark.asyncio
async def test_no_token_means_no_request():
    f = fetch()
    src = S.TeslaSource(f, AsyncMock(return_value=(None, "login_needed")), AUD, clock=Clock())
    assert await src.list_vehicles() is None and src.problem == "login_needed"
    assert (await src.read(CAR, None)) is None and src.problem == "login_needed"
    f.assert_not_called()


@pytest.mark.asyncio
async def test_the_vehicle_list_is_free_and_vehicle_data_is_counted():
    src, _, counter = make(Answer({"response": [CAR]}), Answer(DATA))
    await src.list_vehicles()
    counter.assert_not_called()  # the list is believed to be free
    await src.read(CAR, None)
    counter.assert_called_once()


@pytest.mark.asyncio
async def test_a_408_from_vehicle_data_is_counted_but_offline_and_5xx_are_not():
    src, _, counter = make(Answer(None, "http 408"))
    await src.read(CAR, None)
    counter.assert_called_once()
    src, _, counter = make(Answer(None, "offline"), Answer(None, "http 503"))
    await src.read(CAR, None)
    await src.read(CAR, None)
    counter.assert_not_called()


def test_starting_counts_as_charging():
    data = {**DATA["response"], "charge_state": {**DATA["response"]["charge_state"], "charging_state": "Starting"}}
    assert S.to_state(data, None, NOW).activity == Activity.CHARGING


def test_the_time_of_full_charge_is_fixed_when_it_is_read():
    s = S.to_state(DATA["response"], None, NOW)
    assert s.full_at == NOW + timedelta(minutes=45)
    data = {**DATA["response"], "charge_state": {"charging_state": "Disconnected", "minutes_to_full_charge": 0}}
    assert S.to_state(data, None, NOW).full_at is None


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{"response": None}, ["a"], "text", {"response": {"a": 1}}, {"response": "x"}])
async def test_a_malformed_vehicle_list_is_a_problem_not_a_crash(body):
    src, _, _ = make(Answer(body))
    assert await src.list_vehicles() is None and src.problem == "unavailable"


@pytest.mark.asyncio
async def test_only_dict_items_of_the_vehicle_list_are_kept():
    src, _, _ = make(Answer({"response": [None, "x", {"id": 1, "vin": "V", "display_name": "T", "state": "online"}]}))
    assert await src.list_vehicles() == [{"id": 1, "vin": "V", "display_name": "T", "state": "online"}]
    assert src.problem is None


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [None, {"Retry-After": "\u00b2"}, {"Retry-After": "x"}])
async def test_a_429_with_no_or_unusable_retry_after_waits_the_default(headers):
    clock = Clock()
    answer = Answer(None, "http 429", headers)
    if headers is None:
        answer.headers = None
    src, _, _ = make(answer, clock=clock)
    assert await src.list_vehicles() is None
    assert src.busy_until == NOW + timedelta(seconds=S.DEFAULT_WAIT)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["http 500", "http 503", "http 429", "offline", "rejected", "invalid", "http 404"])
async def test_a_failed_first_read_gives_no_state_at_all_not_an_empty_one(error):
    src, _, _ = make(Answer(None, error))
    assert await src.read(CAR, None) is None and src.problem and src.failed


@pytest.mark.asyncio
async def test_a_read_while_rate_limited_without_values_gives_no_state():
    src, _, _ = make(Answer(None, "http 429"))
    await src.read(CAR, None)
    assert await src.read(CAR, None) is None and src.problem == "rate_limited"
