"""The mirror's fetch_json waits while the screen is off, possibly for hours: every time stamped on an answer
must be the moment the answer arrived, not the moment the question was asked."""

import asyncio
from datetime import UTC, datetime, timedelta

from mirrordash_tesla.fleet.source import TeslaSource
from mirrordash_tesla.plugin import TeslaModule

from .fleet_helpers import Answer, Clock
from .test_hass_source import P, car, ent

WAIT = 8 * 3600  # a night with the screen off


def test_home_assistant_values_are_stamped_when_the_answer_arrived(tmp_path):
    clock = Clock()
    module = TeslaModule({"source": "hass", "url": "http://ha", "token": "t", "prefix": P,
                          "data_dir": str(tmp_path)}, clock=clock)
    module.translate = lambda key, default=None: default
    module.render_template = lambda *args, **kwargs: ""
    fresh = (clock.now + timedelta(seconds=WAIT)).isoformat()
    states = car(**{"binary_sensor.status": ent(f"binary_sensor.{P}_status", "on", updated=fresh)})

    async def fetch_json(*args, **kwargs):
        clock.advance(WAIT)
        return states, None

    module.fetch_json = fetch_json
    asyncio.run(module.render_hass())
    assert module.state.updated_at == datetime.fromisoformat(fresh).astimezone(UTC)


def test_vehicle_data_is_stamped_when_the_answer_arrived():
    clock = Clock()

    async def token():
        return "t", None

    async def fetch_json(*args, **kwargs):
        clock.advance(WAIT)
        return Answer({"response": {"charge_state": {"charging_state": "Charging", "minutes_to_full_charge": 60}}})

    state = asyncio.run(TeslaSource(fetch_json, token, clock=clock).read({"id": 1, "state": "online"}, None))
    assert state.updated_at == clock.now and state.full_at == clock.now + timedelta(minutes=60)
