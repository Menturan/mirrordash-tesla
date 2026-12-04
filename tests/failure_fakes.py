"""A configurable pretend Tesla and a driver that lets the REAL module draw for one screen-on day.

The car is parked all day and falls asleep 15 minutes after its last successful vehicle_data. Options make the
API misbehave: see FakeApi. The clock is fake and starts at 2026-06-10 06:00 Europe/Stockholm; the module
draws every 30 s for `hours` hours (17 = the screen-on day, 06:00-23:00).
"""

import copy
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

from mirrordash_tesla.fleet.auth import TOKEN_URL
from mirrordash_tesla.plugin import TeslaModule

from .fleet_helpers import Answer, Clock
from .tesla_fakes import CHARGING, TOKEN, make_module

START = datetime(2026, 6, 10, 6, 0, tzinfo=ZoneInfo("Europe/Stockholm"))
STEP = timedelta(seconds=30)
SLEEP_AFTER = timedelta(minutes=15)


class FakeApi:
    """fetch_json for the module. Options (all optional): never_sleeps, stale_online (the list says online while
    the car sleeps), data_error / list_error / token_error / partner_error (an error to answer with), headers
    (of the list and vehicle_data errors)."""

    def __init__(self, clock, **options):
        self.clock, self.options = clock, options
        self.calls = Counter()
        self.last_data = clock()
        self.asleep = False

    def tick(self):
        if self.options.get("never_sleeps"):
            self.asleep = False
        elif not self.asleep and self.clock() - self.last_data >= SLEEP_AFTER:
            self.asleep = True

    async def __call__(self, url, **kwargs):
        self.tick()
        o = self.options
        if url == TOKEN_URL:
            self.calls["token:" + kwargs["data"]["grant_type"]] += 1
            return Answer(None, o["token_error"]) if o.get("token_error") else Answer(TOKEN)
        if url.endswith("/partner_accounts"):
            self.calls["partner"] += 1
            return Answer(None, o["partner_error"]) if o.get("partner_error") else Answer({"response": {}})
        if url.endswith("/api/1/vehicles"):
            return self.vehicle_list()
        if url.endswith("/vehicle_data"):
            return self.vehicle_data()
        return Answer(None, "offline")

    def vehicle_list(self):
        self.calls["list"] += 1
        if self.options.get("list_error"):
            return Answer(None, self.options["list_error"], headers=self.options.get("headers"))
        state = "online" if (self.options.get("stale_online") or not self.asleep) else "asleep"
        return Answer({"response": [{"id": 1, "vin": "V", "display_name": "Bil", "state": state}]})

    def vehicle_data(self):
        self.calls["data"] += 1
        if self.asleep:
            return Answer(None, "http 408")
        if self.options.get("data_error"):
            return Answer(None, self.options["data_error"], headers=self.options.get("headers"))
        self.last_data = self.clock()
        data = copy.deepcopy(CHARGING)
        data["response"]["charge_state"]["charging_state"] = "Stopped"
        return Answer(data)

    @property
    def token_calls(self) -> int:
        return sum(n for kind, n in self.calls.items() if kind.startswith("token:"))


@dataclass
class Day:
    api: FakeApi
    module: TeslaModule
    clock: Clock
    asleep_hours: float = 0.0
    shown: list = field(default_factory=list)

    @property
    def data(self) -> int:
        return self.api.calls["data"]


def quiet(module: TeslaModule, api: FakeApi) -> TeslaModule:
    """The module wired to the fake API, with the card drawing and the login card stubbed out (not Fleet's matter)."""
    module.fetch_json = api
    module.data_card = lambda note=None: ""
    module.login_card = lambda: "login"
    return module


def restarted(module: TeslaModule, api: FakeApi) -> TeslaModule:
    """A new process on the same data folder."""
    fresh = TeslaModule({**module.config}, clock=module.clock)
    fresh.render_template = MagicMock(side_effect=lambda name, **context: context)
    fresh.translate = lambda key, default=None: default
    return quiet(fresh, api)


async def run_day(tmp_path, hours=17, restart_every=None, settings=None, between=None, logged_in=True,
                  **options) -> Day:
    """Draw every 30 s for `hours` hours. `restart_every`: minutes between restarts of the module; `between(day,
    step)`: called before each draw (a test's own events)."""
    clock = Clock()
    clock.now = START.astimezone(UTC)
    api = FakeApi(clock, **options)
    module = quiet(make_module(tmp_path, clock=clock, logged_in=logged_in,
                               registered=not options.get("partner_error"), **(settings or {})), api)
    day = Day(api, module, clock)
    for step in range(hours * 120):
        if restart_every and step and step % (restart_every * 2) == 0:
            day.module = restarted(day.module, api)
        if between:
            await between(day, step)
        day.shown.append(await day.module.render())
        api.tick()
        day.asleep_hours += api.asleep * STEP.total_seconds() / 3600
        clock.now += STEP
    return day
