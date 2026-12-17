"""One screen-on day (06:00-23:00, drawn every 30 s) of the REAL module against a misbehaving Tesla, counting
the calls: nothing may cost more than a few dozen billable vehicle_data requests, and nothing may retry faster
than every 10 minutes. The fake clock makes every number the same on every run (see failure_fakes.py)."""

import json
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

from mirrordash_tesla import plugin

from .failure_fakes import run_day
from .tesla_fakes import HOME


@pytest.fixture(autouse=True)
def fixed_address(monkeypatch):
    monkeypatch.setattr(plugin, "mirror_address", lambda: "192.168.1.50")


@pytest.mark.asyncio
async def test_a_normal_parked_car_is_read_once_and_sleeps_all_day(tmp_path):
    day = await run_day(tmp_path)
    assert day.data <= 2 and day.asleep_hours >= 16


@pytest.mark.asyncio
async def test_a_sentry_car_that_never_sleeps_is_read_at_the_paced_rate(tmp_path):
    assert (await run_day(tmp_path, never_sleeps=True)).data <= 50


@pytest.mark.asyncio
async def test_a_list_that_says_online_for_a_sleeping_car_costs_few_reads(tmp_path):
    day = await run_day(tmp_path, stale_online=True)
    assert day.data <= 15 and day.asleep_hours >= 16


@pytest.mark.asyncio
@pytest.mark.parametrize(("error", "headers"), [
    ("rejected", None), ("http 404", None), ("http 429", None), ("http 429", {"Retry-After": "0"}),
    ("invalid", None)], ids=["403", "404", "429", "429 retry-after 0", "invalid json"])
async def test_a_vehicle_data_that_always_answers_with_an_error_backs_off(tmp_path, error, headers):
    day = await run_day(tmp_path, data_error=error, headers=headers, never_sleeps=True)
    assert day.data <= 15 and day.module.budget.used == day.data


@pytest.mark.asyncio
async def test_a_vehicle_data_500_costs_nothing_and_backs_off(tmp_path):
    day = await run_day(tmp_path, data_error="http 500", never_sleeps=True)
    assert day.module.budget.used == 0 and day.data <= 15


@pytest.mark.asyncio
@pytest.mark.parametrize("options", [{"list_error": "rejected"}, {"list_error": "offline"},
                                     {"token_error": "offline"}], ids=["list 401", "list offline", "token offline"])
async def test_a_broken_list_or_token_never_reads_and_retries_at_most_every_10_minutes(tmp_path, options):
    day = await run_day(tmp_path, **options)
    assert day.data == 0 and day.api.calls["list"] <= 110 and day.api.token_calls <= 110


@pytest.mark.asyncio
async def test_restarting_every_5_minutes_does_not_wake_a_parked_car(tmp_path):
    day = await run_day(tmp_path, restart_every=5)
    assert day.asleep_hours >= 15 and day.data <= 5


@pytest.mark.asyncio
async def test_restarting_every_5_minutes_with_a_sentry_car_keeps_the_pace(tmp_path):
    assert (await run_day(tmp_path, restart_every=5, never_sleeps=True)).data <= 50


@pytest.mark.asyncio
async def test_a_partner_registration_that_always_fails_is_tried_a_dozen_times_a_day_at_most(tmp_path):
    day = await run_day(tmp_path, partner_error="http 412")
    assert day.api.calls["partner"] <= 12 and day.data == 0
    assert day.api.calls["token:client_credentials"] <= 12


@pytest.mark.asyncio
async def test_a_partner_registration_that_fails_while_the_mirror_restarts_is_not_retried_for_it(tmp_path):
    day = await run_day(tmp_path, partner_error="http 412", restart_every=5)
    assert day.api.calls["partner"] <= 12


@pytest.mark.asyncio
async def test_a_pasted_code_followed_by_a_callback_login_stays_logged_in_without_a_token_call_per_render(tmp_path):
    async def callback_login(day, step):
        if step == 240:  # two hours in: the owner logs in properly through the callback
            response = await day.module.login(HOME)
            state = parse_qs(urlsplit(response.headers["location"]).query)["state"][0]
            await day.module.callback(HOME, code="callback-code", state=state)

    day = await run_day(tmp_path, logged_in=False, settings={"auth_response": "old-pasted-code"},
                        between=callback_login)
    assert day.module.auth.logged_in and day.shown[-1] == ""  # the card, not the login card
    assert day.api.calls["token:authorization_code"] == 2
    assert day.api.token_calls <= 25  # about one refresh an hour, not one per render


@pytest.mark.asyncio
async def test_a_clock_that_jumps_back_40_days_for_an_hour_keeps_the_months_count_and_polling_resumes(tmp_path):
    seen = {}

    async def wrong_clock(day, step):
        if step == 240:  # 08:00: the clock jumps back 40 days
            seen["before"], seen["data_before"] = day.module.budget.used, day.data
            day.clock.now -= timedelta(days=40)
        if step == 360:  # an hour later NTP puts it right again
            seen["lists_at_fix"], seen["used_wrong"] = day.api.calls["list"], day.module.budget.used
            day.clock.now += timedelta(days=40)
        if step == 360 + 20:  # 10 minutes after
            seen["lists_after"] = day.api.calls["list"]

    day = await run_day(tmp_path, hours=4, between=wrong_clock, never_sleeps=True)
    assert seen["before"] >= 1 and seen["used_wrong"] >= 1  # May's reads were counted on their own
    assert seen["lists_after"] > seen["lists_at_fix"]  # polling resumed within 10 minutes of the right clock
    assert day.module.budget.used >= seen["before"]  # June's count was kept
    months = json.loads((tmp_path / "budget.json").read_text())["months"]
    assert months["2026-06"] >= seen["before"] and months["2026-05"] == seen["used_wrong"]


@pytest.mark.asyncio
async def test_the_budget_is_never_exceeded_even_by_a_car_that_never_sleeps(tmp_path):
    day = await run_day(tmp_path, settings={"monthly_requests": 5}, never_sleeps=True)
    assert day.data <= 5 and day.module.budget.used <= 5
