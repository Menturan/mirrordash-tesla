"""Regression test: a month of the REAL TeslaModule against a modelled car, counting Fleet API calls.

Car model: drives 07:30-08:00 and 17:00-17:30, charges 22:00-02:00 (local), otherwise parked. A parked car
falls asleep only after SLEEP_AFTER without a vehicle_data call (the community-documented behaviour), wakes by
itself when it drives or charges, and answers vehicle_data with a 408 while asleep. The mirror's screen is on
06:00-23:00 and draws every 30 s then; nothing is drawn (and so nothing polled) while it is off. The clock
is fake and starts at 2026-06-01 00:00 Europe/Stockholm.

It guards the bugs this scheme fixed: a car kept awake all day, a budget used up around day 18, and the
vehicle list being counted.
"""

import copy
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from mirrordash_tesla.fleet.auth import TOKEN_URL

from .fleet_helpers import Answer, Clock
from .tesla_fakes import CHARGING, TOKEN, make_module

TZ = ZoneInfo("Europe/Stockholm")
START = datetime(2026, 6, 1, 0, 0, tzinfo=TZ)
DAYS = 30
STEP = timedelta(seconds=30)
SLEEP_AFTER = timedelta(minutes=15)


def what_it_does(local: datetime) -> str:
    minute = local.hour * 60 + local.minute
    if 450 <= minute < 480 or 1020 <= minute < 1050:
        return "driving"
    if minute >= 1320 or minute < 120:
        return "charging"
    return "parked"


@dataclass
class ModelCar:
    """fetch_json for the module, answering like a Tesla that sleeps 15 minutes after its last vehicle_data."""

    clock: Clock
    asleep: bool = False
    last_data: datetime = None
    calls: dict = field(default_factory=lambda: {"list": 0, "data": 0, "ok": 0})

    def __post_init__(self):
        self.last_data = self.clock()

    def tick(self) -> str:
        doing = what_it_does(self.clock().astimezone(TZ))
        if doing != "parked":
            self.asleep = False
        elif not self.asleep and self.clock() - self.last_data >= SLEEP_AFTER:
            self.asleep = True
        return doing

    async def __call__(self, url, **kwargs):
        doing = self.tick()
        if url == TOKEN_URL:
            return Answer(TOKEN)
        if url.endswith("/api/1/vehicles"):
            self.calls["list"] += 1
            state = "asleep" if self.asleep else "online"
            return Answer({"response": [{"id": 1, "vin": "V", "display_name": "Bil", "state": state}]})
        if url.endswith("/vehicle_data"):
            self.calls["data"] += 1
            if self.asleep:
                return Answer(None, "http 408")
            self.last_data = self.clock()
            self.calls["ok"] += 1
            data = copy.deepcopy(CHARGING)
            data["response"]["charge_state"]["charging_state"] = "Charging" if doing == "charging" else "Stopped"
            data["response"]["drive_state"]["shift_state"] = "D" if doing == "driving" else None
            return Answer(data)
        if url.endswith("/partner_accounts"):
            return Answer({"response": {}})
        return Answer(None, "offline")


@dataclass
class Month:
    days: list  # per day: {"data", "ok", "awake_h", "exhausted"}

    @property
    def total_data(self) -> int:
        return sum(d["data"] for d in self.days)

    @property
    def avg_awake_h(self) -> float:
        return sum(d["awake_h"] for d in self.days) / len(self.days)


async def simulate_month(tmp_path, **settings) -> Month:
    clock = Clock()
    clock.now = START.astimezone(UTC)
    car = ModelCar(clock)
    module = make_module(tmp_path, clock=clock, **settings)
    module.fetch_json = car
    module.data_card = lambda note=None: ""  # drawing the card is no Fleet matter, and 60 000 draws are slow
    days, before, awake_steps, exhausted = [], dict(car.calls), 0, False
    end = clock.now + timedelta(days=DAYS)
    while clock.now < end:
        local = clock.now.astimezone(TZ)
        car.tick()
        awake_steps += not car.asleep
        if 6 <= local.hour < 23:
            await module.render()
        exhausted = exhausted or module.budget.exhausted
        clock.now += STEP
        if clock.now.astimezone(TZ).date() != local.date():
            days.append({"data": car.calls["data"] - before["data"], "ok": car.calls["ok"] - before["ok"],
                         "awake_h": awake_steps * STEP.total_seconds() / 3600, "exhausted": exhausted})
            before, awake_steps, exhausted = dict(car.calls), 0, False
    return Month(days)


@pytest.mark.asyncio
async def test_the_default_budget_lasts_the_month_and_lets_the_car_sleep(tmp_path):
    month = await simulate_month(tmp_path)
    assert len(month.days) == DAYS
    assert month.total_data <= 4500
    assert not any(d["exhausted"] for d in month.days)
    assert month.avg_awake_h <= 8
    assert all(d["ok"] >= 1 for d in month.days)  # data flows every day


@pytest.mark.asyncio
async def test_a_tight_budget_still_gets_data_to_the_end_of_the_month(tmp_path):
    month = await simulate_month(tmp_path, monthly_requests=600)
    assert len(month.days) == DAYS
    assert month.total_data <= 600
    assert not any(d["exhausted"] for d in month.days[:-1])  # never used up before the last day
    assert month.days[-1]["ok"] >= 1  # the last day still has successful reads
