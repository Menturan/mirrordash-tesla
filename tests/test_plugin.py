"""The module end to end: settings in, what the template gets out. The clock is fake (2026-06-10 10:30 UTC,
12:30 in Stockholm: mid-month, mid-day); nothing here depends on the real time."""

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest

from mirrordash_tesla import plugin
from mirrordash_tesla.fleet.schedule import Schedule
from mirrordash_tesla.vehicle import Activity, Tires, VehicleState
from mirrordash_tesla.vehicle_logic import merge_asleep, pick_vehicle

from .fleet_helpers import NOW, Answer
from .tesla_fakes import (
    DOMAIN,
    HOME,
    FakeFetch,
    FakeRequest,
    FakeTesla,
    make_module,
    subdir,
)


@pytest.fixture(autouse=True)
def fixed_address(monkeypatch):
    monkeypatch.setattr(plugin, "mirror_address", lambda: "192.168.1.50")


# ── Setting up and logging in ──
@pytest.mark.asyncio
async def test_unconfigured_fleet_says_what_to_set_up_and_calls_nothing(tmp_path):
    module = make_module(tmp_path, client_id="", logged_in=False)
    shown = await module.render()
    assert shown["kind"] == "message" and "client ID" in shown["message"]["text"]
    assert module.tesla.calls == []


@pytest.mark.asyncio
async def test_not_logged_in_shows_the_login_address_and_its_qr_code(tmp_path):
    module = make_module(tmp_path, logged_in=False)
    shown = await module.render()
    assert shown["kind"] == "login"
    assert shown["login"]["url"] == "http://192.168.1.50/api/modules/tesla/login"
    assert shown["login"]["qr"].startswith("<svg")
    assert module.tesla.calls == []


@pytest.mark.asyncio
async def test_the_login_route_redirects_to_tesla_with_the_mirrors_callback_in_the_state(tmp_path):
    module = make_module(tmp_path, logged_in=False)
    response = await module.login(HOME)
    location = urlsplit(response.headers["location"])
    query = parse_qs(location.query)
    assert location.netloc == "auth.tesla.com" and query["client_id"] == ["id"]
    assert query["redirect_uri"] == [f"https://{DOMAIN}/callback"]
    from mirrordash_tesla.fleet.auth import parse_state
    assert parse_state(query["state"][0])[0] == "http://192.168.1.50/api/modules/tesla/callback"


@pytest.mark.asyncio
async def test_the_callback_logs_in_and_registers_the_partner(tmp_path):
    module = make_module(tmp_path, logged_in=False, registered=False)
    state = parse_qs(urlsplit((await module.login(HOME)).headers["location"]).query)["state"][0]
    response = await module.callback(HOME, code="the-code", state=state)
    assert module.auth.logged_in
    assert module.partner.registered(DOMAIN)
    assert "Logged in to Tesla." in response.body.decode()
    assert any(url.endswith("/partner_accounts") for url, _ in module.tesla.calls)
    assert module.changed.is_set()
    assert "the-code" not in response.body.decode()


@pytest.mark.asyncio
async def test_a_callback_with_the_wrong_state_does_not_log_in(tmp_path):
    module = make_module(tmp_path, logged_in=False)
    await module.login(HOME)
    response = await module.callback(HOME, code="the-code", state="bogus")
    assert not module.auth.logged_in
    assert "did not work" in response.body.decode()


@pytest.mark.asyncio
async def test_a_failed_partner_registration_is_shown_on_the_callback_page_and_the_card(tmp_path):
    tesla = FakeTesla()
    tesla.errors["/partner_accounts"] = "http 412"
    module = make_module(tmp_path, tesla, logged_in=False, registered=False)
    state = parse_qs(urlsplit((await module.login(HOME)).headers["location"]).query)["state"][0]
    response = await module.callback(HOME, code="c", state=state)
    assert "registering your app failed" in response.body.decode()
    shown = await module.render()
    assert shown["kind"] == "message" and "refused the registration" in shown["message"]["text"]
    calls = len(tesla.calls)
    await module.render()  # not retried at every render
    assert len(tesla.calls) == calls


@pytest.mark.asyncio
async def test_pasting_the_code_in_the_settings_logs_in(tmp_path):
    module = make_module(tmp_path, logged_in=False, auth_response="the-code")
    shown = await module.render()
    assert module.auth.logged_in and shown["kind"] == "data"
    token_calls = [kw["data"] for url, kw in module.tesla.calls if url.endswith("/token")]
    assert token_calls[0]["code"] == "the-code"


# ── Polling, pacing and the budget ──
@pytest.mark.asyncio
async def test_polling_is_paced_and_only_vehicle_data_counts(tmp_path):
    module = make_module(tmp_path)
    shown = await module.render()
    assert shown["kind"] == "data" and shown["card"]["hero"]["pct"] == "68"
    assert len(module.tesla.fleet_calls()) == 2  # the list and vehicle_data
    assert module.budget.used == 1  # the list is free
    await module.render()
    module.the_clock.advance(599)  # a charging car is read every 600 s
    await module.render()
    assert len(module.tesla.fleet_calls()) == 2 and module.budget.used == 1
    module.the_clock.advance(2)
    await module.render()
    assert len(module.tesla.fleet_calls()) == 4 and module.budget.used == 2


@pytest.mark.asyncio
async def test_a_parked_car_is_not_read_for_21_minutes_but_the_list_is_checked_every_10(tmp_path):
    module = make_module(tmp_path)
    module.tesla.data["response"]["charge_state"]["charging_state"] = "Stopped"
    await module.render()
    assert module.budget.used == 1
    for _ in range(2):  # at 10 and 20 minutes: list only
        module.the_clock.advance(601)
        await module.render()
    assert len(module.tesla.fleet_calls()) == 4 and module.budget.used == 1
    module.the_clock.advance(61 * 2)  # 22 minutes: the suspension is over and the car is still online
    await module.render()
    assert module.budget.used == 2


@pytest.mark.asyncio
async def test_a_car_that_woke_is_read_at_once(tmp_path):
    module = make_module(tmp_path)
    module.tesla.data["response"]["charge_state"]["charging_state"] = "Stopped"
    await module.render()
    module.tesla.vehicles[0]["state"] = "asleep"
    module.the_clock.advance(601)
    await module.render()
    assert module.budget.used == 1
    module.tesla.vehicles[0]["state"] = "online"
    module.the_clock.advance(601)  # the read is not due for 21 minutes, but the car just woke
    await module.render()
    assert module.budget.used == 2


@pytest.mark.asyncio
async def test_a_failed_list_is_tried_again_after_10_minutes(tmp_path):
    tesla = FakeTesla()
    tesla.errors["/api/1/vehicles"] = "offline"
    module = make_module(tmp_path, tesla)
    await module.render()
    module.the_clock.advance(599)
    await module.render()
    assert len(tesla.fleet_calls()) == 1
    module.the_clock.advance(2)
    await module.render()
    assert len(tesla.fleet_calls()) == 2


@pytest.mark.asyncio
async def test_a_sleeping_car_is_never_asked_for_data_and_keeps_its_last_values(tmp_path):
    module = make_module(tmp_path)
    await module.render()
    module.tesla.vehicles[0]["state"] = "asleep"
    module.the_clock.advance(601)
    before = len(module.tesla.calls)
    shown = await module.render()
    assert module.tesla.calls[before:] and not any(url.endswith("/vehicle_data") for url, _ in module.tesla.calls[before:])
    card = shown["card"]
    assert card["status"]["text"] == "Asleep since 12:40" and card["dim"]
    assert card["hero"]["pct"] == "68" and card["tires"]["pressures"] == ["2,9", "2,9", "2,4", "2,9"]
    assert card["stats"] == [] or all(s["label"] != "Power" for s in card["stats"])  # charging figures are not kept


def test_merge_keeps_the_previous_value_for_what_a_sleeping_car_leaves_out():
    previous = VehicleState(activity=Activity.PARKED, battery_level=60, range_km=200, odometer_km=5000,
                            tires=Tires(2.9, None, 2.4, 2.9), open_parts=("doors",), minutes_to_full=30)
    new = VehicleState(activity=Activity.ASLEEP, battery_level=None, odometer_km=5100, tires=Tires(None, 2.8, None, None))
    merged = merge_asleep(new, previous)
    assert (merged.battery_level, merged.range_km, merged.odometer_km) == (60, 200, 5100)
    assert merged.tires == Tires(2.9, 2.8, 2.4, 2.9) and merged.open_parts == ("doors",)
    assert merged.minutes_to_full is None
    awake = VehicleState(activity=Activity.PARKED)
    assert merge_asleep(awake, previous) is awake


@pytest.mark.asyncio
async def test_a_used_up_budget_shows_the_last_values_and_calls_nothing(tmp_path):
    module = make_module(tmp_path, monthly_requests=1)
    await module.render()
    assert module.budget.exhausted
    calls = len(module.tesla.calls)
    module.the_clock.advance(3600)
    shown = await module.render()
    assert len(module.tesla.calls) == calls
    card = shown["card"]
    assert card["status"] == {"text": "Monthly budget used up – showing the last known values",
                              "icon": "triangle-alert", "cls": "err"}
    assert card["hero"]["pct"] == "68" and card["dim"] and card["footer"]["api_error"]
    assert card["hero"]["rate"] is None and all(s["label"] not in ("Power", "Full") for s in card["stats"])
    assert card["footer"]["api"] == "API 1/1"


@pytest.mark.asyncio
async def test_a_used_up_budget_without_any_values_is_a_message(tmp_path):
    (tmp_path / "budget.json").write_text(json.dumps({"month": "2026-06", "used": 10}))
    module = make_module(tmp_path, monthly_requests=10)
    shown = await module.render()
    assert shown["kind"] == "message" and "budget" in shown["message"]["text"]
    assert module.tesla.calls == []


@pytest.mark.asyncio
async def test_one_401_while_logged_in_is_not_a_login_card(tmp_path):
    module = make_module(tmp_path)
    await module.render()
    module.tesla.errors["/api/1/vehicles"] = "rejected"
    module.the_clock.advance(601)
    shown = await module.render()
    assert module.auth.logged_in
    assert shown["kind"] == "data" and shown["card"]["status"]["text"].startswith("Can't reach Tesla")
    assert shown["card"]["hero"]["pct"] == "68"


@pytest.mark.asyncio
async def test_a_refused_refresh_token_asks_for_a_new_login(tmp_path):
    tesla = FakeTesla()
    tesla.errors["/token"] = "http 400"
    module = make_module(tmp_path, tesla)
    shown = await module.render()
    assert shown["kind"] == "login" and not module.auth.logged_in


@pytest.mark.asyncio
async def test_a_failed_first_poll_without_values_is_a_message(tmp_path):
    tesla = FakeTesla()
    tesla.errors["/api/1/vehicles"] = "offline"
    module = make_module(tmp_path, tesla)
    shown = await module.render()
    assert shown["kind"] == "message" and "Can't reach Tesla" in shown["message"]["text"]
    assert module.budget.used == 0  # no answer is not billed


@pytest.mark.asyncio
async def test_the_car_is_picked_by_vin_or_name_and_a_missing_one_is_said(tmp_path):
    vehicles = [{"id": 1, "vin": "VIN1", "display_name": "Alpha", "state": "online"},
                {"id": 2, "vin": "VIN2", "display_name": "Beta", "state": "online"}]
    assert pick_vehicle(vehicles, "")["id"] == 1
    assert pick_vehicle(vehicles, " beta ")["id"] == 2 and pick_vehicle(vehicles, "vin2")["id"] == 2
    assert pick_vehicle(vehicles, "gamma") is None
    tesla = FakeTesla()
    tesla.vehicles = vehicles
    module = make_module(tmp_path, tesla, vehicle="Gamma")
    shown = await module.render()
    assert shown["kind"] == "message" and "Gamma" in shown["message"]["text"]
    assert not any(url.endswith("/vehicle_data") for url, _ in tesla.calls)
    module = make_module(subdir(tmp_path, "b"), tesla, vehicle="BETA")
    await module.render()
    assert any("/vehicles/2/vehicle_data" in url for url, _ in tesla.calls)


# ── Saving ──
@pytest.mark.asyncio
async def test_the_state_and_the_poll_time_survive_a_restart(tmp_path):
    first = make_module(tmp_path)
    await first.render()
    second = make_module(tmp_path, clock=first.the_clock, logged_in=False, registered=False)
    assert second.state.battery_level == 68 and second.state.activity is Activity.CHARGING
    assert second.state.updated_at == NOW and second.next_poll_at == first.next_poll_at
    shown = await second.render()
    assert shown["card"]["hero"]["pct"] == "68"
    assert second.tesla.fleet_calls() == []  # not due yet: a restart makes no call


@pytest.mark.asyncio
async def test_the_asleep_since_time_is_saved_as_text(tmp_path):
    module = make_module(tmp_path)
    module.tesla.vehicles[0]["state"] = "asleep"
    await module.render()
    saved = json.loads((tmp_path / "state.json").read_text())
    assert saved["state"]["asleep_since"] == NOW.isoformat() and saved["state"]["activity"] == "asleep"
    assert make_module(tmp_path, logged_in=False).state.asleep_since == NOW


# ── What the card shows ──
@pytest.mark.asyncio
async def test_the_charging_card_in_swedish_formats(tmp_path):
    module = make_module(tmp_path)
    card = (await module.render())["card"]
    assert card["status"] == {"text": "Charging · 7,2 kW · full 14:40", "icon": "zap", "cls": "is-charging"}
    assert card["hero"] == {"pct": "68", "range": "312", "unit": "km", "rate": "+ 38 km/h"}
    assert card["led"] == {"fill": 68, "limit": 90, "label": "Limit 90 %"}
    assert [(c["icon"], c["text"]) for c in card["chips"]] == [("lock", "Locked"), ("eye", "Sentry on"), ("fan", "Climate off")]
    assert card["stats"] == [{"label": "Power", "value": "7,2 kW"}, {"label": "Full", "value": "14:40"},
                             {"label": "Inside", "value": "21 °"}, {"label": "Outside", "value": "4 °"}]
    assert card["tires"]["low"] == [False, False, True, False]
    assert [s["label"] for s in card["side_stats"]] == ["Odometer"]  # software is off by default
    assert card["footer"] == {"updated": "Last updated 12:30", "api": "API 1/4\u202f500",
                              "api_error": False}


@pytest.mark.asyncio
async def test_the_time_of_full_charge_follows_the_12_hour_setting(tmp_path):
    module = make_module(tmp_path, globals={"language": "en", "timezone": "Europe/Stockholm", "time_format": "12h"})
    card = (await module.render())["card"]
    assert card["status"]["text"].endswith("full 2:40 PM")
    assert card["footer"]["updated"] == "Last updated 12:30 PM" and card["footer"]["api"] == "API 1/4,500"


@pytest.mark.asyncio
async def test_only_the_chosen_fields_are_shown(tmp_path):
    module = make_module(tmp_path, fields=["status_line"])
    card = (await module.render())["card"]
    assert card["status"]["text"].startswith("Charging")
    assert card["chips"] == [] and card["stats"] == [] and card["side_stats"] == []
    assert card["tires"] is None and card["insurance"] is None
    assert card["led"]["limit"] is None and card["hero"]["rate"] is None
    module = make_module(subdir(tmp_path, "x"), fields=["software", "open_parts"])
    module.tesla.data["response"]["vehicle_state"]["df"] = 1
    card = (await module.render())["card"]
    assert card["status"] is None
    assert card["side_stats"] == [{"label": "Software", "value": "2025.20.7"}]
    assert card["chips"] == [{"icon": "triangle-alert", "text": "Open: doors", "cls": "warn"}]


@pytest.mark.asyncio
async def test_parked_driving_and_low_battery(tmp_path):
    module = make_module(tmp_path)
    module.tesla.data["response"]["charge_state"].update(charging_state="Disconnected", battery_level=14)
    card = (await module.render())["card"]
    assert card["status"]["text"] == "Parked · Locked" and card["low_message"] == "Low battery"
    assert card["cls"] == "is-low" and card["hero"]["rate"] is None
    module = make_module(subdir(tmp_path, "d"))
    module.tesla.data["response"]["drive_state"]["shift_state"] = "D"
    card = (await module.render())["card"]
    assert card["status"] == {"text": "Driving", "icon": None, "cls": "driving"} and card["low_message"] is None


@pytest.mark.asyncio
async def test_distances_in_mil_end_to_end(tmp_path):
    module = make_module(tmp_path, unit="mil", insurance_start="2026-01-01", insurance_odometer=1000,
                         insurance_allowed=1500)
    assert module.insurance_odometer == 10000 and module.insurance_allowed == 15000
    card = (await module.render())["card"]
    assert card["hero"]["range"] == "31" and card["hero"]["unit"] == "mil" and card["hero"]["rate"] == "+ 3,8 mil/h"
    assert card["side_stats"][0]["value"] == "1\u202f842 mil"
    assert card["side_stats"][0]["value"].endswith(" mil")
    assert card["insurance"]["of"] == "of 1 500"


@pytest.mark.asyncio
async def test_the_mirrors_distance_unit_is_followed_by_default(tmp_path):
    module = make_module(tmp_path, globals={"language": "en", "timezone": "UTC", "distance_unit": "miles"})
    card = (await module.render())["card"]
    assert card["hero"]["range"] == "194" and card["hero"]["unit"] == "mi"


@pytest.mark.asyncio
async def test_insurance_ahead_of_plan_sets_the_flag_and_over_the_allowance_says_so(tmp_path):
    odometer_km = 11445.0 * 1.609344  # what the fake car reports: 18 420 km
    module = make_module(tmp_path, insurance_start="2026-01-01", insurance_odometer=17000, insurance_allowed=1000)
    insurance = (await module.render())["card"]["insurance"]
    assert insurance["ahead"] and insurance["cls"] == "is-warnline"
    assert insurance["fill"] == 100 and insurance["value"] == "419 km over"
    module = make_module(subdir(tmp_path, "ok"), insurance_start="2026-01-01",
                         insurance_odometer=round(odometer_km) - 1500, insurance_allowed=15000)
    insurance = (await module.render())["card"]["insurance"]
    assert not insurance["ahead"] and insurance["cls"] == "is-ins" and insurance["value"].endswith(" left")
    assert 0 < insurance["fill"] < 20 and insurance["marker"] == pytest.approx(160 / 365 * 100, abs=0.1)


@pytest.mark.asyncio
async def test_no_insurance_row_without_settings(tmp_path):
    assert (await make_module(tmp_path).render())["card"]["insurance"] is None


# ── Home Assistant ──
def ha_states(prefix="my_tesla", battery="68", charging="charging"):
    def e(entity_id, state, **attrs):
        return {"entity_id": entity_id, "state": state, "attributes": attrs, "last_updated": "2026-06-10T10:20:00+00:00"}
    return [e(f"binary_sensor.{prefix}_status", "on"), e(f"sensor.{prefix}_battery_level", battery, unit_of_measurement="%"),
            e(f"sensor.{prefix}_battery_range", "312", unit_of_measurement="km"),
            e(f"sensor.{prefix}_charging", charging), e(f"sensor.{prefix}_charger_power", "7.2", unit_of_measurement="kW"),
            e(f"lock.{prefix}_lock", "locked")]


def ha_module(tmp_path, states, error=None, **settings):
    module = make_module(tmp_path, **{"source": "hass", "url": "http://ha:8123", "token": "t", "prefix": "my_tesla", **settings})
    module.fetch_json = MagicMock(side_effect=None)
    calls = []

    async def fetch(url, **kwargs):
        calls.append((url, kwargs))
        return Answer(states, error)
    module.fetch_json = fetch
    module.ha_calls = calls
    return module


@pytest.mark.asyncio
async def test_home_assistant_happy_path(tmp_path):
    module = ha_module(tmp_path, ha_states())
    shown = await module.render()
    card = shown["card"]
    assert module.ha_calls[0][0] == "http://ha:8123/api/states"
    assert card["hero"]["pct"] == "68" and card["status"]["text"].startswith("Charging · 7,2 kW")
    assert card["footer"]["api"] is None  # the API budget is a Fleet matter


@pytest.mark.asyncio
async def test_home_assistant_without_a_matching_prefix_suggests_the_candidates(tmp_path):
    module = ha_module(tmp_path, ha_states(prefix="other_car"))
    shown = await module.render()
    assert shown["kind"] == "message"
    assert "my_tesla" in shown["message"]["text"] and "other_car" in shown["message"]["text"]


@pytest.mark.asyncio
async def test_home_assistant_problems_keep_the_last_values(tmp_path):
    module = ha_module(tmp_path, ha_states())
    await module.render()

    async def rejected(url, **kwargs):
        return Answer(None, "rejected")
    module.fetch_json = rejected
    shown = await module.render()
    assert shown["card"]["status"]["text"].startswith("Home Assistant rejected") and shown["card"]["hero"]["pct"] == "68"


@pytest.mark.asyncio
async def test_home_assistant_asleep_keeps_the_last_values(tmp_path):
    module = ha_module(tmp_path, ha_states())
    await module.render()

    async def asleep(url, **kwargs):
        return Answer(ha_states(battery="unavailable") + [{"entity_id": "binary_sensor.my_tesla_status", "state": "off",
                                                           "attributes": {}, "last_updated": "2026-06-10T10:25:00+00:00"}])
    module.fetch_json = asleep
    card = (await module.render())["card"]
    assert card["hero"]["pct"] == "68" and card["status"]["text"].startswith("Asleep since") and card["dim"]


@pytest.mark.asyncio
async def test_home_assistant_unconfigured(tmp_path):
    module = make_module(tmp_path, source="hass")
    assert (await module.render())["kind"] == "message"


# ── Preview ──
PREVIEW = Path(plugin.__file__).parent / "preview"


def preview_fetch(calls):
    """What the mirror's preview does: answer from preview/fixtures.json by host and path pattern."""
    from fnmatch import fnmatchcase
    fixtures = json.loads((PREVIEW / "fixtures.json").read_text())["answers"]

    async def fetch(url, **kwargs):
        calls.append(url)
        parts = urlsplit(url)
        for pattern, name in fixtures.items():
            if fnmatchcase(parts.netloc + parts.path, pattern):
                return Answer(json.loads((PREVIEW / name).read_text()))
        return Answer(None, "offline")
    return fetch


@pytest.mark.asyncio
@pytest.mark.parametrize("settings", [{}, {"source": "hass", "prefix": "typed_wrongly"}])
async def test_the_preview_draws_from_the_sample_answers_without_login_or_settings(tmp_path, settings):
    calls = []
    module = make_module(tmp_path, logged_in=False, registered=False, preview=True, client_id="", client_secret="",
                         domain="", **settings)
    module.fetch_json = preview_fetch(calls)
    shown = await module.render()
    assert shown["kind"] == "data" and calls
    card = shown["card"]
    assert card["hero"]["pct"] == "68" and card["status"]["cls"] == "is-charging"
    assert card["tires"]["low"] == [False, False, True, False]
    assert not any("partner_accounts" in url for url in calls)
    assert any(stat["label"] == "Full" for stat in card["stats"])  # both sources show when it will be full


# ── The real template ──
@pytest.fixture
def draw(tmp_path):
    from jinja2 import Environment, FileSystemLoader, select_autoescape
    env = Environment(loader=FileSystemLoader(Path(plugin.__file__).parent / "templates"),
                      autoescape=select_autoescape(["html"]))
    translations = json.loads((Path(plugin.__file__).parent / "translations" / "sv.json").read_text())

    def make(**settings):
        module = make_module(tmp_path, **settings)
        module.translate = lambda key, default=None: translations.get(key, default)
        module.render_template = lambda name, **context: env.get_template(name).render(
            translations=translations, show_header=True, heading="", **context)
        return module
    return make


@pytest.mark.asyncio
async def test_the_real_template_draws_the_charging_card(draw):
    module = draw(insurance_start="2026-01-01", insurance_odometer=18000, insurance_allowed=15000,
                  fields=["status_line", "charge_limit", "rate", "power", "time_to_full", "locked", "sentry",
                          "climate", "inside_temp", "outside_temp", "insurance", "tires", "odometer", "software"])
    html = await module.render()
    for text in ("Min bil", "Laddar · 7,2 kW · fullt 14:40", "68", "312", "Gräns 90 %", "Låst", "Sentry på",
                 "Klimat av", "Effekt", "Försäkring", "kvar", "Däcktryck (bar)", "2,4", "2025.20.7",
                 "Senast uppdaterad 12:30", 'data-lucide="zap"', 'class="tw low"', "t-pulse"):
        assert text in html, text
    assert "<script" not in html


@pytest.mark.asyncio
async def test_the_real_template_draws_login_message_and_stale_cards(draw, tmp_path):
    html = await draw(logged_in=False).render()
    assert "Logga in" in html and "<svg" in html and "/api/modules/tesla/login" in html and "<script" not in html
    html = await draw(client_id="", logged_in=False).render()
    assert "klient-ID" in html and "module-message" in html
    module = draw(monthly_requests=1)
    await module.render()
    module.the_clock.advance(3600)
    html = await module.render()
    assert "Månadsbudget slut" in html and "t-dim" in html and 'class="err"' in html


@pytest.mark.asyncio
async def test_the_real_template_leaves_out_what_is_not_shown(draw):
    html = await draw(fields=["status_line"]).render()
    body = html.split("</style>")[1]
    for gone in ("t-chips", "t-stats", "t-ins", "t-tirebox", "t-zone", "t-rate", "t-low"):
        assert gone not in body, gone
    assert "t-status" in body and "t-pct" in body


@pytest.mark.asyncio
async def test_a_charge_above_the_limit_fills_the_line_to_the_real_level(tmp_path):
    from dataclasses import replace
    module = make_module(tmp_path)
    await module.render()
    module.state = replace(module.state, battery_level=95, charge_limit=90)
    card = module.data_card()
    assert card["card"]["led"]["fill"] == 95


@pytest.mark.asyncio
async def test_the_charging_pulse_can_be_switched_off(tmp_path):
    assert (await make_module(tmp_path).render())["animate"] is True
    assert (await make_module(tmp_path, charging_animation=False).render())["animate"] is False


# ── Failure modes: the schedule, the global read gate and the backoffs ──
def data_calls(module):
    return [url for url, _ in module.tesla.calls if url.endswith("/vehicle_data")]


def token_grants(module):
    return [kw["data"]["grant_type"] for url, kw in module.tesla.calls if url.endswith("/token")]


@pytest.mark.asyncio
async def test_a_408_while_the_list_says_online_is_not_a_wake_and_backs_off_10_20_40_minutes(tmp_path):
    module = make_module(tmp_path)
    module.tesla.errors["/vehicle_data"] = "http 408"
    shown = await module.render()
    assert shown["card"]["status"]["text"].startswith("Asleep")  # still shown asleep
    assert module.schedule.was_asleep is False and module.schedule.failures == 1 and module.budget.used == 1
    for gap, reads in ((599, 1), (2, 2), (1199, 2), (2, 3), (2399, 3), (2, 4)):  # 10, then 20, then 40 minutes
        module.the_clock.advance(gap)
        await module.render()
        assert len(data_calls(module)) == reads


@pytest.mark.asyncio
async def test_a_good_read_after_failures_resets_the_backoff(tmp_path):
    module = make_module(tmp_path)
    module.tesla.errors["/vehicle_data"] = "http 403"
    await module.render()
    module.the_clock.advance(601)
    await module.render()
    assert module.schedule.failures == 2
    del module.tesla.errors["/vehicle_data"]
    module.the_clock.advance(1201)
    await module.render()
    assert module.schedule.failures == 0 and len(data_calls(module)) == 3


@pytest.mark.asyncio
async def test_an_unbillable_failure_costs_nothing_but_also_backs_off(tmp_path):
    module = make_module(tmp_path)  # a 5xx may still have reached the car: retrying every 10 min keeps it awake
    module.tesla.errors["/vehicle_data"] = "http 500"
    for _ in range(4):
        await module.render()
        module.the_clock.advance(601)
    assert len(data_calls(module)) == 3 and module.budget.used == 0 and module.schedule.failures == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(("retry_after", "wait"), [("3600", 3600), ("0", 600), ("", 600)])
async def test_a_429s_retry_after_wins_over_the_backoff_only_when_longer(tmp_path, retry_after, wait):
    class TooMany(FakeTesla):
        async def __call__(self, url, **kwargs):
            if url.endswith("/vehicle_data"):
                self.calls.append((url, kwargs))
                return Answer(None, "http 429", headers={"Retry-After": retry_after} if retry_after else None)
            return await super().__call__(url, **kwargs)

    module = make_module(tmp_path, TooMany())
    await module.render()
    assert module.schedule.failures == 1
    assert module.schedule.next_read_at == NOW + timedelta(seconds=wait)


@pytest.mark.asyncio
async def test_a_woken_car_is_not_read_sooner_than_the_spacing_after_the_last_attempt(tmp_path):
    module = make_module(tmp_path)
    module.schedule = Schedule(last_attempt=NOW - timedelta(seconds=60), was_asleep=True)
    await module.render()
    assert data_calls(module) == []  # woke 60 s after an attempt: the 180 s spacing holds it back
    assert module.next_poll_at == NOW + timedelta(seconds=120)
    module.the_clock.advance(121)
    await module.render()
    assert len(data_calls(module)) == 1


@pytest.mark.asyncio
async def test_the_schedule_is_saved_and_a_restart_follows_it(tmp_path):
    first = make_module(tmp_path)
    first.tesla.data["response"]["charge_state"]["charging_state"] = "Stopped"
    await first.render()
    saved = json.loads((tmp_path / "state.json").read_text())["schedule"]
    assert saved == {"next_read_at": (NOW + timedelta(minutes=21)).isoformat(), "last_attempt": NOW.isoformat(),
                     "was_asleep": False, "failures": 0}
    first.the_clock.advance(300)
    second = make_module(tmp_path, clock=first.the_clock, logged_in=False, registered=False)
    assert second.schedule == first.schedule
    second.next_poll_at = None  # even a poll that is due after the restart finds the suspension kept
    await second.render()
    assert data_calls(second) == [] and second.budget.used == 1


@pytest.mark.asyncio
async def test_a_file_from_before_the_schedule_existed_reads_once_at_the_first_poll(tmp_path):
    first = make_module(tmp_path)
    await first.render()
    path = tmp_path / "state.json"
    old = json.loads(path.read_text())
    del old["schedule"]
    path.write_text(json.dumps(old))
    second = make_module(tmp_path, clock=first.the_clock, logged_in=False, registered=False)
    assert second.schedule == Schedule()
    second.the_clock.advance(601)
    await second.render()
    assert len(data_calls(second)) == 1


@pytest.mark.asyncio
async def test_the_very_first_start_reads_at_once(tmp_path):
    module = make_module(tmp_path)
    await module.render()
    assert len(data_calls(module)) == 1


@pytest.mark.asyncio
async def test_a_failed_partner_registration_waits_longer_each_time_and_not_for_a_restart(tmp_path):
    tesla = FakeTesla()
    tesla.errors["/partner_accounts"] = "http 412"
    module = make_module(tmp_path, tesla, registered=False)
    posts = lambda m: [u for u, _ in m.tesla.calls if u.endswith("/partner_accounts")]
    await module.render()
    again = make_module(tmp_path, tesla, clock=module.the_clock, registered=False)  # a restart
    again.the_clock.advance(300)
    shown = await again.render()
    assert len(posts(again)) == 1 and "refused the registration" in shown["message"]["text"]  # the saved problem
    again.the_clock.advance(301)
    await again.render()
    assert len(posts(again)) == 2
    again.the_clock.advance(1199)
    await again.render()
    assert len(posts(again)) == 2
    again.the_clock.advance(2)  # the second wait was 20 minutes
    await again.render()
    assert len(posts(again)) == 3


@pytest.mark.asyncio
async def test_a_login_tries_the_partner_at_once_even_while_it_waits(tmp_path):
    tesla = FakeTesla()
    tesla.errors["/partner_accounts"] = "http 412"
    module = make_module(tmp_path, tesla, registered=False)
    await module.render()
    del tesla.errors["/partner_accounts"]
    assert await module.ensure_partner() is False  # waiting
    assert await module.ensure_partner(force=True) is True and module.partner.registered(DOMAIN)


@pytest.mark.asyncio
async def test_a_partner_retry_time_left_by_a_wrong_clock_counts_as_due(tmp_path):
    tesla = FakeTesla()
    tesla.errors["/partner_accounts"] = "http 412"
    module = make_module(tmp_path, tesla, registered=False)
    await module.render()
    module.the_clock.advance(-40 * 86400)  # the clock jumps back: the retry time is now 40 days ahead
    await module.render()
    assert len([u for u, _ in tesla.calls if u.endswith("/partner_accounts")]) == 2


@pytest.mark.asyncio
async def test_a_code_pasted_earlier_is_not_sent_again_after_a_callback_login(tmp_path):
    module = make_module(tmp_path, logged_in=False, auth_response="old-pasted-code")
    await module.render()
    assert module.auth.logged_in
    state = parse_qs(urlsplit((await module.login(HOME)).headers["location"]).query)["state"][0]
    await module.callback(HOME, code="callback-code", state=state)
    for _ in range(3):
        module.the_clock.advance(3600)
        await module.render()
    codes = [kw["data"]["code"] for url, kw in module.tesla.calls
             if url.endswith("/token") and kw["data"]["grant_type"] == "authorization_code"]
    assert codes == ["old-pasted-code", "callback-code"] and module.auth.logged_in


@pytest.mark.asyncio
async def test_a_refused_pasted_code_does_not_log_out_the_owner(tmp_path):
    class CodeRefused(FakeTesla):
        async def __call__(self, url, **kwargs):
            if (kwargs.get("data") or {}).get("grant_type") == "authorization_code":
                self.calls.append((url, kwargs))
                return Answer(None, "http 400")
            return await super().__call__(url, **kwargs)

    module = make_module(tmp_path, CodeRefused(), auth_response="bad-code")
    shown = await module.render()
    assert module.auth.logged_in and shown["kind"] == "data"
    module.the_clock.advance(3600)
    await module.render()
    assert token_grants(module).count("authorization_code") == 1


@pytest.mark.asyncio
async def test_times_left_by_a_wrong_clock_are_treated_as_due(tmp_path):
    module = make_module(tmp_path)
    module.tesla.data["response"]["charge_state"]["charging_state"] = "Stopped"
    await module.render()
    module.next_poll_at = NOW + timedelta(days=40)
    module.schedule = replace(module.schedule, next_read_at=NOW + timedelta(days=40))
    module.the_clock.advance(200)
    await module.render()
    assert len(data_calls(module)) == 2


# ── Fixes found in review ──
def translated(module, language):
    texts = json.loads((Path(plugin.__file__).parent / "translations" / f"{language}.json").read_text())
    module.translate = lambda key, default=None: texts.get(key, default)
    return module


@pytest.mark.asyncio
async def test_a_naive_time_in_state_json_does_not_crash_the_render(tmp_path):
    (tmp_path / "state.json").write_text(json.dumps({
        "state": {"name": "Bil", "activity": "parked", "battery_level": 50, "updated_at": "2026-06-10T10:00:00"},
        "next_poll_at": "2026-06-10T10:40:00",
        "schedule": {"next_read_at": "2026-06-10T10:45:00", "last_attempt": "2026-06-10T10:25:00"}}))
    module = make_module(tmp_path)
    shown = await module.render()
    assert shown["card"]["hero"]["pct"] == "50"
    assert (tmp_path / "state.json").exists() and module.next_poll_at.tzinfo is not None


@pytest.mark.asyncio
async def test_changing_the_car_drops_the_old_cars_values_and_schedule(tmp_path):
    tesla = FakeTesla()
    tesla.vehicles = [{"id": 1, "vin": "VIN1", "display_name": "Min bil", "state": "online"},
                      {"id": 2, "vin": "VIN2", "display_name": "Andra", "state": "asleep"}]
    first = make_module(tmp_path)
    await first.render()
    assert first.state.battery_level == 68 and first.schedule.next_read_at is not None
    second = make_module(tmp_path, tesla, clock=first.the_clock, vehicle="VIN2")  # a restart with another car
    shown = await second.render()
    assert shown["card"]["hero"]["pct"] == "–"  # not the first car's 68 % under the second's name
    assert second.state.battery_level is None and second.state.activity is Activity.ASLEEP
    assert second.schedule.next_read_at is None


@pytest.mark.asyncio
async def test_changing_to_an_online_car_reads_it_at_once(tmp_path):
    tesla = FakeTesla()
    tesla.vehicles = [{"id": 1, "vin": "VIN1", "display_name": "Min bil", "state": "online"},
                      {"id": 2, "vin": "VIN2", "display_name": "Andra", "state": "online"}]
    first = make_module(tmp_path, tesla)
    await first.render()
    tesla.data["response"]["charge_state"]["battery_level"] = 33
    second = make_module(tmp_path, tesla, clock=first.the_clock, vehicle="VIN2")
    shown = await second.render()
    assert shown["card"]["hero"]["pct"] == "33"
    assert any("/vehicles/2/vehicle_data" in url for url, _ in tesla.calls)


@pytest.mark.asyncio
async def test_the_same_car_after_a_restart_keeps_its_values_and_schedule(tmp_path):
    first = make_module(tmp_path)
    await first.render()
    second = make_module(tmp_path, clock=first.the_clock)
    await second.render()
    assert second.state.battery_level == 68 and len(data_calls(second)) == 0


@pytest.mark.asyncio
async def test_a_list_that_puts_another_car_first_is_another_car_even_with_the_setting_empty(tmp_path):
    first = make_module(tmp_path)
    await first.render()
    tesla = FakeTesla()
    tesla.vehicles = [{"id": 2, "vin": "VIN2", "display_name": "Andra", "state": "asleep"}]
    second = make_module(tmp_path, tesla, clock=first.the_clock)
    second.next_poll_at = None  # the poll is due
    await second.render()
    assert second.state.battery_level is None and second.vehicle_key == "VIN2"


@pytest.mark.asyncio
async def test_a_file_saved_before_the_car_was_remembered_keeps_its_values(tmp_path):
    first = make_module(tmp_path)
    await first.render()
    saved = json.loads((tmp_path / "state.json").read_text())
    del saved["vehicle"]
    (tmp_path / "state.json").write_text(json.dumps(saved))
    second = make_module(tmp_path, clock=first.the_clock)
    await second.render()
    assert second.state.battery_level == 68


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [None, "", "abc", 4500.5, float("inf"), 0, -3, True])
async def test_a_bad_monthly_requests_setting_falls_back_to_4500(tmp_path, value):
    module = make_module(tmp_path, monthly_requests=value)
    assert module.budget.monthly_limit == 4500


def test_a_good_monthly_requests_setting_is_used(tmp_path):
    assert make_module(tmp_path, monthly_requests=1200).budget.monthly_limit == 1200
    assert make_module(subdir(tmp_path, "b"), monthly_requests="900").budget.monthly_limit == 900


@pytest.mark.asyncio
async def test_a_partner_problem_on_the_card_is_translated(tmp_path):
    tesla = FakeTesla()
    tesla.errors["/partner_accounts"] = "http 412"
    module = translated(make_module(tmp_path, tesla, registered=False), "sv")
    text = (await module.render())["message"]["text"]
    assert text.startswith("Tesla nekade registreringen (HTTP 412).") and f"{DOMAIN}/.well-known" in text
    tesla = FakeTesla()
    tesla.errors["/token"] = "http 401"
    module = translated(make_module(subdir(tmp_path, "t"), tesla, registered=False), "sv")
    assert (await module.render())["message"]["text"] == \
        "Tesla godtog inte klient-ID och klienthemlighet. Kontrollera dem i inställningarna."


@pytest.mark.asyncio
async def test_the_callback_page_gives_the_partner_problem_in_english(tmp_path):
    tesla = FakeTesla()
    tesla.errors["/partner_accounts"] = "http 412"
    module = translated(make_module(tmp_path, tesla, logged_in=False, registered=False), "sv")
    state = parse_qs(urlsplit((await module.login(HOME)).headers["location"]).query)["state"][0]
    body = (await module.callback(HOME, code="c", state=state)).body.decode()
    assert "Tesla refused the registration (HTTP 412)" in body


@pytest.mark.asyncio
async def test_waiting_for_a_partner_retry_without_a_known_problem_says_so(tmp_path):
    module = translated(make_module(tmp_path, registered=False), "sv")
    module.partner.retry_at = lambda domain=None: NOW + timedelta(minutes=5)
    module.partner.problem = lambda domain=None: None
    text = (await module.render())["message"]["text"]
    assert text == "Väntar på att registrera appen hos Tesla. Försöker igen snart."
    assert module.tesla.calls == []


def card_at(tmp_path, language="en", time_format="24h", **state):
    module = translated(make_module(tmp_path, globals={"language": language, "timezone": "Europe/Stockholm",
                                                       "time_format": time_format}), language)
    module.state = VehicleState(**state)
    return module.data_card()["card"]


def test_a_time_that_is_not_today_gets_a_short_date(tmp_path):
    long_ago = datetime(2026, 6, 4, 7, 30, tzinfo=UTC)  # 09:30 in Stockholm, six days before NOW
    assert card_at(tmp_path, "sv", updated_at=long_ago)["footer"]["updated"] == "Senast uppdaterad 4 jun 09:30"
    assert card_at(subdir(tmp_path, "en"), updated_at=long_ago)["footer"]["updated"] == "Last updated Jun 4 09:30"
    assert card_at(subdir(tmp_path, "h"), time_format="12h", updated_at=long_ago)["footer"]["updated"] \
        == "Last updated Jun 4 9:30 AM"
    asleep = card_at(subdir(tmp_path, "a"), "sv", activity=Activity.ASLEEP, asleep_since=long_ago)
    assert asleep["status"]["text"] == "Sover sedan 4 jun 09:30"


def test_a_time_earlier_today_in_the_mirrors_zone_has_no_date(tmp_path):
    just_after_midnight_there = datetime(2026, 6, 9, 22, 30, tzinfo=UTC)  # 00:30 on June 10 in Stockholm
    assert card_at(tmp_path, updated_at=just_after_midnight_there)["footer"]["updated"] == "Last updated 00:30"
    yesterday_there = datetime(2026, 6, 9, 21, 30, tzinfo=UTC)  # 23:30 on June 9 in Stockholm
    assert card_at(subdir(tmp_path, "y"), updated_at=yesterday_there)["footer"]["updated"] == "Last updated Jun 9 23:30"


@pytest.mark.asyncio
async def test_the_time_of_full_charge_does_not_move_when_the_card_is_redrawn(tmp_path):
    module = make_module(tmp_path)
    first = (await module.render())["card"]
    module.the_clock.advance(120)  # a redraw, not a new read
    again = module.data_card()["card"]
    assert first["status"] == again["status"] and first["stats"] == again["stats"]
    assert "14:40" in again["status"]["text"]


def test_charging_figures_and_the_full_time_are_dropped_when_asleep_or_noted(tmp_path):
    charging = VehicleState(activity=Activity.CHARGING, minutes_to_full=30, full_at=NOW + timedelta(minutes=30))
    slept = merge_asleep(VehicleState(activity=Activity.ASLEEP), charging)
    assert slept.full_at is None and slept.minutes_to_full is None
    module = translated(make_module(tmp_path), "en")
    module.state = charging
    card = module.data_card("Can't reach Tesla")["card"]
    assert card["stats"] == [] or all(s["label"] != "Full" for s in card["stats"])


@pytest.mark.asyncio
async def test_an_empty_odometer_at_start_means_no_insurance_row_but_zero_is_zero(tmp_path):
    base = {"insurance_start": "2026-01-01", "insurance_allowed": 15000}
    assert (await make_module(tmp_path, **base).render())["card"]["insurance"] is None
    assert (await make_module(subdir(tmp_path, "e"), insurance_odometer="", **base).render())["card"]["insurance"] is None
    shown = await make_module(subdir(tmp_path, "z"), insurance_odometer=0, **base).render()
    assert shown["card"]["insurance"]["ahead"] is True  # 18 420 km driven since 0


PARTNER_CASES = [
    # (what fails, the error, English words that must be on the card, words that must never be)
    ("/partner_accounts", "offline", "Can't reach Tesla to register the app. Trying again later.", ("offline", "refused")),
    ("/partner_accounts", "http 503", "Can't reach Tesla to register the app. Trying again later.", ("503", "refused")),
    ("/partner_accounts", "http 429", "Can't reach Tesla to register the app. Trying again later.", ("429", "refused")),
    ("/partner_accounts", "invalid", "Can't reach Tesla to register the app. Trying again later.", ("invalid", "refused")),
    ("/partner_accounts", "rejected", "Tesla refused the registration (HTTP 401/403).", ("rejected",)),
    ("/partner_accounts", "http 412", "Tesla refused the registration (HTTP 412).", ()),
    ("/token", "offline", "Can't reach Tesla to register the app. Trying again later.", ("unavailable", "refused")),
    ("/token", "http 401", "Tesla did not accept the client ID and secret. Check them in the settings.",
     ("login_needed", "partner token")),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("part, error, words, never", PARTNER_CASES)
async def test_a_partner_problem_is_put_in_words_without_internal_codes(tmp_path, part, error, words, never):
    tesla = FakeTesla()
    tesla.errors[part] = error
    module = translated(make_module(tmp_path, tesla, registered=False), "en")
    text = (await module.render())["message"]["text"]
    assert text.startswith(words)
    assert not any(word in text for word in never)
    assert "None" not in text and "{" not in text


@pytest.mark.asyncio
@pytest.mark.parametrize("part, error, swedish", [
    ("/partner_accounts", "offline", "Kan inte nå Tesla för att registrera appen. Försöker igen senare."),
    ("/partner_accounts", "rejected", "Tesla nekade registreringen (HTTP 401/403)."),
    ("/token", "http 401", "Tesla godtog inte klient-ID och klienthemlighet."),
])
async def test_the_partner_problems_are_translated_without_english_codes(tmp_path, part, error, swedish):
    tesla = FakeTesla()
    tesla.errors[part] = error
    module = translated(make_module(tmp_path, tesla, registered=False), "sv")
    text = (await module.render())["message"]["text"]
    assert text.startswith(swedish)
    assert not any(word in text for word in ("rejected", "offline", "login_needed", "unavailable"))


# ── Home Assistant: the full time, a lost car ──
def ha_charging_states(done="2026-06-10T12:05:30+00:00"):
    return ha_states() + [{"entity_id": "sensor.my_tesla_time_to_full_charge", "state": done, "attributes": {},
                           "last_updated": "2026-06-10T10:20:00+00:00"}]


def lost_states():
    return [{"entity_id": "binary_sensor.my_tesla_status", "state": "unavailable", "attributes": {},
             "last_updated": "2026-06-10T10:25:00+00:00"},
            {"entity_id": "sensor.my_tesla_battery_level", "state": "unavailable", "attributes": {},
             "last_updated": "2026-06-10T10:25:00+00:00"}]


@pytest.mark.asyncio
async def test_home_assistants_full_time_gives_the_same_card_at_every_redraw(tmp_path):
    module = ha_module(tmp_path, ha_charging_states())
    first = (await module.render())["card"]
    module.the_clock.advance(30)
    again = (await module.render())["card"]
    assert first == again
    assert first["status"]["text"].endswith("full 14:06")  # Stockholm; rounded from 12:05:30 UTC


@pytest.mark.asyncio
async def test_a_car_home_assistant_lost_keeps_the_last_values_with_a_note_and_saves_nothing_empty(tmp_path):
    module = translated(ha_module(tmp_path, ha_states()), "sv")
    await module.render()
    saved = (tmp_path / "state.json").read_text()

    async def lost(url, **kwargs):
        return Answer(lost_states())
    module.fetch_json = lost
    card = (await module.render())["card"]
    assert card["status"]["text"] == "Home Assistant når inte bilen – visar senast kända värden"
    assert card["hero"]["pct"] == "68" and card["dim"]
    assert (tmp_path / "state.json").read_text() == saved
    assert module.state.battery_level == 68 and module.state.activity is Activity.CHARGING


@pytest.mark.asyncio
async def test_a_car_home_assistant_lost_without_earlier_values_is_a_message(tmp_path):
    module = translated(ha_module(tmp_path, lost_states()), "en")
    shown = await module.render()
    assert shown["kind"] == "message"
    assert shown["message"]["text"] == "Home Assistant can't reach the car."  # no "last known values" to show
    assert not (tmp_path / "state.json").exists()


def test_a_full_time_that_has_passed_is_not_shown(tmp_path):
    module = translated(make_module(tmp_path), "en")
    module.state = VehicleState(activity=Activity.CHARGING, charging_power_kw=7.2, battery_level=70,
                                minutes_to_full=0, full_at=NOW - timedelta(minutes=1))
    card = module.data_card()["card"]
    assert card["status"]["text"] == "Charging · 7,2 kW"
    assert all(s["label"] != "Full" for s in card["stats"])
    module.state = replace(module.state, minutes_to_full=5, full_at=NOW + timedelta(minutes=5))
    card = module.data_card()["card"]
    assert card["status"]["text"].endswith("full 12:35") and any(s["label"] == "Full" for s in card["stats"])


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["http 500", "http 429", "offline", "rejected"])
async def test_a_failed_first_vehicle_data_is_a_message_and_saves_no_empty_values(tmp_path, error):
    tesla = FakeTesla()
    tesla.errors["/vehicle_data"] = error
    module = make_module(tmp_path, tesla)
    shown = await module.render()
    assert shown["kind"] == "message" and shown["message"]["text"] == "Can't reach Tesla. Trying again soon."
    assert module.state is None
    assert make_module(tmp_path).state is None  # after a restart nothing is shown as "last known" either


@pytest.mark.asyncio
async def test_after_a_failed_first_read_the_next_good_one_shows_the_card(tmp_path):
    tesla = FakeTesla()
    tesla.errors["/vehicle_data"] = "http 500"
    module = make_module(tmp_path, tesla)
    await module.render()
    del tesla.errors["/vehicle_data"]
    module.the_clock.advance(3 * 3600)
    assert (await module.render())["kind"] == "data"


# ── A list call that returns hours late (the mirror's fetch_json waits while the screen is off) ──
class SlowList(FakeTesla):
    """The first vehicle list answers 8 hours late: the clock has moved on when the answer arrives."""

    def __init__(self, clock, hours=8):
        super().__init__()
        self.clock, self.hours, self.slow = clock, hours, True

    async def __call__(self, url, **kwargs):
        if self.slow and url.endswith("/api/1/vehicles"):
            self.slow = False
            self.clock.advance(self.hours * 3600)
        return await super().__call__(url, **kwargs)


@pytest.mark.asyncio
async def test_a_late_list_answer_plans_from_when_it_arrived_not_from_when_it_was_asked(tmp_path):
    from .fleet_helpers import Clock
    clock = Clock()
    tesla = SlowList(clock)
    tesla.data["response"]["charge_state"]["charging_state"] = "Disconnected"
    module = make_module(tmp_path, tesla, clock=clock)
    await module.render()
    arrived = clock()
    assert module.schedule.last_attempt == arrived
    assert module.schedule.next_read_at >= arrived + timedelta(minutes=21)
    assert module.next_poll_at > arrived
    clock.advance(30)
    await module.render()
    assert len([u for u, _ in tesla.calls if u.endswith("/vehicle_data")]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["list_fails", "asleep", "not_due"])
async def test_a_late_answer_schedules_from_its_arrival_in_every_branch(tmp_path, how):
    from .fleet_helpers import Clock
    clock = Clock()
    tesla = SlowList(clock)
    module = make_module(tmp_path, tesla, clock=clock)
    if how == "list_fails":
        tesla.errors["/api/1/vehicles"] = "offline"
    if how == "asleep":
        tesla.vehicles[0]["state"] = "asleep"
    if how == "not_due":
        module.schedule = Schedule(next_read_at=NOW + timedelta(hours=9), last_attempt=NOW, was_asleep=False,
                                   failures=0)
    await module.render()
    assert module.next_poll_at > clock()


@pytest.mark.asyncio
async def test_an_unwritable_data_dir_does_not_make_every_render_call_tesla_for_the_partner(tmp_path, monkeypatch):
    from mirrordash_tesla import jsonfile
    tesla = FakeTesla()
    tesla.errors["/partner_accounts"] = "http 412"
    module = make_module(tmp_path, tesla, registered=False)
    monkeypatch.setattr(jsonfile, "save", lambda path, data: False)  # a read-only disk
    for _ in range(5):
        await module.render()
        module.the_clock.advance(30)
    assert len([u for u, _ in tesla.calls if u.endswith("/partner_accounts")]) == 1


@pytest.mark.asyncio
async def test_a_registration_that_could_not_be_saved_still_counts_while_running(tmp_path, monkeypatch):
    from mirrordash_tesla import jsonfile
    tesla = FakeTesla()
    module = make_module(tmp_path, tesla, registered=False)
    monkeypatch.setattr(jsonfile, "save", lambda path, data: False)
    for _ in range(3):
        await module.render()
    assert len([u for u, _ in tesla.calls if u.endswith("/partner_accounts")]) == 1


@pytest.mark.asyncio
async def test_the_home_assistant_preview_always_shows_a_full_time_even_when_the_sample_one_has_passed(tmp_path):
    from .fleet_helpers import Clock
    clock = Clock()
    clock.advance(200 * 24 * 3600)  # the sample's fixed "full at" (2026-11-02) lies in the past
    module = make_module(tmp_path, clock=clock, source="hass", preview=True, client_id="", client_secret="", domain="")
    module.fetch_json = preview_fetch([])
    card = (await module.render())["card"]
    assert card["status"]["cls"] == "is-charging"
    full = clock() + plugin.PREVIEW_FULL_IN
    local = full.astimezone(module.tz)
    assert f"{local:%H:%M}" in card["status"]["text"]
    assert ("Full", module.card.moment_text(full)) in [(s["label"], s["value"]) for s in card["stats"]]


# ── An insurance setting that can't be read ──
@pytest.mark.asyncio
@pytest.mark.parametrize("settings", [
    {"insurance_start": "2026-02-31", "insurance_odometer": "18000", "insurance_allowed": "15000"},
    {"insurance_start": "2026-01-01", "insurance_odometer": "18 000", "insurance_allowed": "15000"},
    {"insurance_start": "2026-01-01", "insurance_odometer": "18000", "insurance_allowed": "abc"}])
async def test_an_insurance_setting_that_cannot_be_read_shows_a_hint_instead_of_hiding_the_row(tmp_path, settings):
    module = make_module(tmp_path, fields=["insurance"], **settings)
    card = (await module.render())["card"]
    assert card["insurance"] == {"hint": "Insurance: check the start date and numbers in the settings"}


@pytest.mark.asyncio
async def test_an_insurance_row_left_empty_on_purpose_stays_hidden_and_a_good_one_shows(tmp_path):
    assert (await make_module(tmp_path, fields=["insurance"]).render())["card"]["insurance"] is None
    good = make_module(tmp_path, fields=["insurance"], insurance_start="2026-01-01", insurance_odometer=11000,
                       insurance_allowed=12000)
    assert "hint" not in (await good.render())["card"]["insurance"]


@pytest.mark.asyncio
async def test_the_real_template_draws_the_insurance_hint_without_a_line(draw):
    module = draw(fields=["insurance"], insurance_start="2026-02-31", insurance_odometer="1", insurance_allowed="2")
    html = await module.render()
    assert "Försäkring: kontrollera startdatum och siffror i inställningarna" in html
    row = html.split('<div class="t-ins">')[1].split('class="t-bottom"')[0]
    assert "t-track" not in row and "t-marker" not in row


# ── The full time names its day when it is not today ──
@pytest.mark.asyncio
async def test_the_full_time_names_the_day_when_it_is_not_today(tmp_path):
    tesla = FakeTesla()
    tesla.data["response"]["charge_state"]["minutes_to_full_charge"] = 14 * 60  # 02:30 Stockholm, tomorrow
    module = make_module(tmp_path, tesla, fields=["status_line", "time_to_full"])
    card = (await module.render())["card"]
    assert "full Jun 11 02:30" in card["status"]["text"]
    assert ("Full", "Jun 11 02:30") in [(s["label"], s["value"]) for s in card["stats"]]


@pytest.mark.asyncio
async def test_the_error_note_stays_while_the_read_backs_off_and_goes_when_a_read_succeeds(tmp_path):
    module = make_module(tmp_path)
    assert (await module.render())["card"]["status"]["icon"] == "zap"
    module.tesla.errors["/vehicle_data"] = "http 500"
    for _ in range(15):  # 150 minutes: the free list works, the reads are backed off up to 2 hours
        module.the_clock.advance(600)
        status = (await module.render())["card"]["status"]
        assert status["cls"] == "err" and status["text"].startswith("Can't reach Tesla")
    assert module.schedule.failures > 0
    del module.tesla.errors["/vehicle_data"]
    for _ in range(13):  # the next read is due at most 2 hours after the last failure
        module.the_clock.advance(600)
        shown = await module.render()
        if module.schedule.failures == 0:
            break
    assert module.schedule.failures == 0
    assert shown["card"]["status"]["icon"] == "zap"


# ── The callback answers within the SDK's time even while the mirror's screen is off ──
@pytest.mark.asyncio
async def test_a_callback_that_waits_for_the_screen_answers_in_time_and_finishes_later(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin, "CALLBACK_WAIT", 0.05)
    screen_on = asyncio.Event()
    tesla = FakeTesla()

    async def fetch_when_screen_is_on(url, **kwargs):
        await screen_on.wait()
        return await tesla(url, **kwargs)

    module = make_module(tmp_path, tesla, logged_in=False, registered=False)
    state = parse_qs(urlsplit((await module.login(HOME)).headers["location"]).query)["state"][0]
    module.fetch_json = fetch_when_screen_is_on
    response = await module.callback(HOME, code="the-code", state=state)
    assert "finishes logging in as soon as its screen is on" in response.body.decode()
    assert not module.auth.logged_in
    screen_on.set()
    await asyncio.wait_for(module.login_task, 2)
    assert module.auth.logged_in and module.partner.registered(DOMAIN)
    assert module.changed.is_set() and module.next_poll_at is None


# ── The login only from the home network ──
@pytest.mark.asyncio
@pytest.mark.parametrize("host", ["8.8.8.8", "93.184.216.34", None, "not-an-ip"])
async def test_the_login_routes_refuse_callers_outside_the_home_network(tmp_path, host):
    module = make_module(tmp_path, logged_in=False, registered=False)
    outside = FakeRequest(host)
    response = await module.login(outside)
    assert response.status_code == 403 and "home network" in response.body.decode()
    response = await module.callback(outside, code="the-code", state="s")
    assert response.status_code == 403 and not module.auth.logged_in
    assert module.tesla.calls == []  # no token call


@pytest.mark.asyncio
@pytest.mark.parametrize("host", ["192.168.1.20", "10.0.0.7", "172.16.5.5", "127.0.0.1", "::1", "169.254.1.1", "fd00::1"])
async def test_the_login_routes_accept_private_and_loopback_callers(tmp_path, host):
    module = make_module(tmp_path, logged_in=False)
    assert (await module.login(FakeRequest(host))).status_code == 302
    assert (await module.callback(FakeRequest(host), error="access_denied")).status_code == 200


# ── The public key check before the login ──
def key_module(tmp_path, answer=None, **settings):
    module = make_module(tmp_path, logged_in=False, registered=False, **settings)
    module.fetch = FakeFetch(answer)
    return module


@pytest.mark.asyncio
@pytest.mark.parametrize("answer, text", [
    (Answer(None, "http 404"), "No public key at https://me.example.org/.well-known/appspecific/com.tesla.3p.public-key.pem yet."),
    (Answer(None, "rejected"), "No public key at"),
    (Answer(b"Put your public key here"), "is not a public key yet"),
    (Answer(None, "offline"), "Can't reach me.example.org"),
    (Answer(None, "http 503"), "Can't reach me.example.org"),
])
async def test_a_failed_key_check_shows_a_message_instead_of_the_login_card(tmp_path, answer, text):
    module = key_module(tmp_path, answer)
    shown = await module.render()
    assert shown["kind"] == "message" and text in shown["message"]["text"]
    url, kwargs = module.fetch.calls[0]
    assert url.endswith("/.well-known/appspecific/com.tesla.3p.public-key.pem")
    assert kwargs == {"max_age": 0, "cache": False, "timeout": 10}


@pytest.mark.asyncio
async def test_the_key_check_is_repeated_at_most_every_60_seconds(tmp_path):
    module = key_module(tmp_path, Answer(None, "http 404"))
    await module.render()
    module.the_clock.advance(59)
    assert (await module.render())["kind"] == "message"
    assert len(module.fetch.calls) == 1
    module.the_clock.advance(2)
    await module.render()
    assert len(module.fetch.calls) == 2


@pytest.mark.asyncio
async def test_a_passed_key_check_shows_the_login_card_and_is_not_repeated(tmp_path):
    module = key_module(tmp_path)
    assert (await module.render())["kind"] == "login"
    module.the_clock.advance(3600)
    assert (await module.render())["kind"] == "login"
    assert len(module.fetch.calls) == 1


@pytest.mark.asyncio
async def test_the_login_card_follows_once_the_key_is_there(tmp_path):
    module = key_module(tmp_path, Answer(None, "http 404"))
    assert (await module.render())["kind"] == "message"
    module.fetch.answer = Answer(module_key())
    module.the_clock.advance(61)
    assert (await module.render())["kind"] == "login"


def module_key():
    from .tesla_fakes import KEY
    return KEY


@pytest.mark.asyncio
async def test_the_preview_and_a_registered_app_never_check_the_key(tmp_path):
    preview = make_module(tmp_path, preview=True, logged_in=False)
    preview.fetch = FakeFetch(Answer(None, "http 404"))
    await preview.render()
    registered = make_module(subdir(tmp_path, "r"), logged_in=False)
    registered.fetch = FakeFetch(Answer(None, "http 404"))
    assert (await registered.render())["kind"] == "login"
    assert preview.fetch.calls == [] and registered.fetch.calls == []


@pytest.mark.asyncio
async def test_a_logged_in_module_does_not_check_the_key(tmp_path):
    module = make_module(tmp_path)
    module.fetch = FakeFetch(Answer(None, "http 404"))
    assert (await module.render())["kind"] == "data"
    assert module.fetch.calls == []


# ── The Domain setting ──
@pytest.mark.parametrize("typed", ["http://me.example.org", "me.example.org/callback", "Me.Example.Org", " https://me.example.org/ "])
def test_the_domain_setting_is_read_in_any_form(tmp_path, typed):
    assert make_module(tmp_path, domain=typed).domain == "me.example.org"


# ── Home Assistant: the prefix is optional ──
@pytest.mark.asyncio
async def test_without_a_prefix_the_only_car_is_used(tmp_path):
    shown = await ha_module(tmp_path, ha_states(), prefix="").render()
    assert shown["kind"] == "data" and shown["card"]["hero"]["pct"] == "68"


@pytest.mark.asyncio
async def test_without_a_prefix_and_without_a_car_the_card_says_so(tmp_path):
    shown = await ha_module(tmp_path, [], prefix="").render()
    assert shown["message"]["text"] == "No Tesla found in Home Assistant."


@pytest.mark.asyncio
async def test_without_a_prefix_and_with_several_cars_they_are_listed(tmp_path):
    states = ha_states() + ha_states(prefix="model_y")
    shown = await ha_module(tmp_path, states, prefix="").render()
    assert "Several cars" in shown["message"]["text"] and "model_y, my_tesla" in shown["message"]["text"]


@pytest.mark.asyncio
async def test_a_typed_prefix_picks_one_of_several_cars(tmp_path):
    states = ha_states() + ha_states(prefix="model_y", battery="40")
    shown = await ha_module(tmp_path, states, prefix="model_y").render()
    assert shown["card"]["hero"]["pct"] == "40"


@pytest.mark.asyncio
async def test_home_assistant_needs_the_address_and_token_only(tmp_path):
    shown = await ha_module(tmp_path, ha_states(), token="", prefix="").render()
    assert "address and token" in shown["message"]["text"]


# ── The setup progress bar ──
def bar(shown):
    p = shown["progress"]
    return p["segments"], p["before"] + str(p["n"]) + p["after"]


@pytest.mark.asyncio
async def test_each_setup_step_shows_its_own_progress(tmp_path):
    shown = await make_module(subdir(tmp_path, "1"), client_id="", logged_in=False).render()
    assert bar(shown) == (["n", "", "", "", ""], "Step 1 of 5 · Settings")

    module = make_module(subdir(tmp_path, "2"), logged_in=False, registered=False)
    module.fetch = FakeFetch(Answer(None, "http 404"))
    shown = await module.render()
    assert shown["kind"] == "message"
    assert bar(shown) == (["d", "x", "", "", ""], "Step 2 of 5 · Public key")  # a problem: the error colour

    shown = await make_module(subdir(tmp_path, "3"), logged_in=False).render()
    assert shown["kind"] == "login"
    assert bar(shown) == (["d", "d", "n", "", ""], "Step 3 of 5 · Log in")

    tesla = FakeTesla()
    tesla.errors["/partner_accounts"] = "http 412"
    shown = await make_module(subdir(tmp_path, "4"), tesla, registered=False).render()
    assert bar(shown) == (["d", "d", "d", "x", ""], "Step 4 of 5 · Register the app")

    tesla = FakeTesla()
    tesla.errors["/api/1/vehicles"] = "offline"
    shown = await make_module(subdir(tmp_path, "5"), tesla).render()
    assert bar(shown) == (["d", "d", "d", "d", "n"], "Step 5 of 5 · First reading")


@pytest.mark.asyncio
async def test_the_progress_bar_is_gone_with_data_and_for_home_assistant_and_the_preview(tmp_path):
    module = make_module(tmp_path)
    shown = await module.render()
    assert shown["kind"] == "data" and "progress" not in shown
    again = make_module(tmp_path, clock=module.the_clock)
    assert again.state is not None and again.progress(5) is None  # saved state: no bar after a restart either

    hass = make_module(subdir(tmp_path, "h"), source="hass", hass_url="", hass_token="")
    shown = await hass.render()
    assert shown["kind"] == "message" and shown.get("progress") is None

    preview = make_module(subdir(tmp_path, "p"), logged_in=False, registered=False, preview=True, client_id="")
    assert preview.progress(3) is None


@pytest.mark.asyncio
async def test_the_progress_label_is_translated(draw):
    module = draw(client_id="", logged_in=False)
    html = await module.render()
    assert "Steg" in html and "Inställningar" in html and html.count('aria-hidden="true"') >= 1
