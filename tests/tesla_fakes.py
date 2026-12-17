"""A pretend Tesla (and the mirror around the module) for the plugin tests."""

import copy
import json
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlsplit

from mirrordash_tesla.fleet.auth import AUDIENCE_EU, TOKEN_URL
from mirrordash_tesla.plugin import TeslaModule

from .fleet_helpers import Answer, Clock

DOMAIN = "me.example.org"
SETTINGS = {"client_id": "id", "client_secret": "secret", "domain": DOMAIN, "api_path": "/api/modules/tesla",
            "globals": {"language": "sv", "timezone": "Europe/Stockholm", "time_format": "24h"}}
TOKEN = {"access_token": "access", "refresh_token": "refresh2", "expires_in": 3600}

# Metric after Tesla's miles: 193.9 mi = 312 km, 11.4 mi = 18.3 km ...
CHARGING = {"response": {
    "display_name": "Min bil",
    "charge_state": {"battery_level": 68, "battery_range": 193.9, "charge_limit_soc": 90, "charging_state": "Charging",
                     "charger_power": 7.2, "charge_rate": 23.6, "minutes_to_full_charge": 130},
    "climate_state": {"inside_temp": 21.0, "outside_temp": 4.0, "is_climate_on": False},
    "vehicle_state": {"locked": True, "sentry_mode": True, "odometer": 11445.0, "car_version": "2025.20.7 abc",
                      "tpms_pressure_fl": 2.9, "tpms_pressure_fr": 2.9, "tpms_pressure_rl": 2.4, "tpms_pressure_rr": 2.9},
    "drive_state": {"shift_state": None}}}


class FakeRequest:
    """The bit of a request the login routes read: who is calling."""

    def __init__(self, host):
        self.client = MagicMock(host=host)


HOME = FakeRequest("192.168.1.20")  # a phone on the home network
KEY = b"-----BEGIN PUBLIC KEY-----\nMFkw\n-----END PUBLIC KEY-----\n"


class FakeFetch:
    """The mirror's raw fetch: answers the public key check with `answer`, and remembers its calls."""

    def __init__(self, answer=None):
        self.answer = answer or Answer(KEY)
        self.calls: list[tuple[str, dict]] = []

    async def __call__(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.answer


class FakeTesla:
    """fetch_json for the module: answers Tesla's token, partner, vehicle list and vehicle_data calls."""

    def __init__(self):
        self.vehicles = [{"id": 1, "vin": "VIN1", "display_name": "Min bil", "state": "online"}]
        self.data = copy.deepcopy(CHARGING)
        self.errors: dict[str, str] = {}  # a url's last part -> an error to answer with
        self.calls: list[tuple[str, dict]] = []

    def fleet_calls(self):
        return [c for c in self.calls if "/api/1/vehicles" in c[0]]

    async def __call__(self, url, **kwargs):
        self.calls.append((url, kwargs))
        for part, error in self.errors.items():
            if url.endswith(part):
                return Answer(None, error)
        if url == TOKEN_URL:
            return Answer(TOKEN)
        if url.endswith("/partner_accounts"):
            return Answer({"response": {}})
        if url.endswith("/vehicle_data"):
            return Answer(self.data)
        if url.endswith("/api/1/vehicles"):
            return Answer({"response": self.vehicles})
        return Answer(None, "offline")


def make_module(tmp_path, tesla=None, logged_in=True, registered=True, clock=None, **settings):
    """The module as the mirror sets it up, with the mirror's helpers replaced by fakes."""
    if logged_in:
        (tmp_path / "token.json").write_text(json.dumps({"refresh_token": "refresh"}))
    if registered:
        (tmp_path / "partner.json").write_text(json.dumps({"domain": DOMAIN, "audience": AUDIENCE_EU, "client_id": "id"}))
    clock = clock or Clock()
    module = TeslaModule({**SETTINGS, "data_dir": str(tmp_path), **settings}, clock=clock)
    module.render_template = MagicMock(side_effect=lambda name, **context: context)  # returns what the template gets
    module.translate = lambda key, default=None: default
    module.tesla = tesla or FakeTesla()
    module.fetch_json = module.tesla
    module.fetch = FakeFetch()
    module.the_clock = clock
    return module


def callback_state(module) -> str:
    """The state Tesla would hand back: the one in the login address the module started."""
    import asyncio
    response = asyncio.run(module.login(HOME))
    return parse_qs(urlsplit(response.headers["location"]).query)["state"][0]


def subdir(path, name):
    """A second data_dir inside the test's, for a second module in the same test."""
    folder = path / name
    folder.mkdir()
    return folder
