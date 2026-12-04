"""Insurance mileage allowance: how much of this year's allowed distance is used.

The insurance year rolls over by itself on the start date's anniversary. The owner types the odometer
only for the first period, so for later periods we remember the first odometer reading seen on or after
the anniversary (insurance.json in data_dir). If the owner edits the settings, the settings win and the
remembered values are thrown away.
"""

import json
import os
from dataclasses import dataclass
from datetime import date

AHEAD_MARGIN = 0.10  # used share may exceed the elapsed share by this much before the card warns
STORE_FILE = "insurance.json"


@dataclass(frozen=True)
class InsuranceStatus:
    used_km: float
    remaining_km: float  # negative when over the allowance
    allowed_km: float
    used_share: float  # 0 .. above 1 when over
    expected_share: float  # how much of the period has passed today (0..1)
    ahead: bool  # driving faster than the allowance lasts
    period_start: date
    period_end: date  # the next anniversary: the first day of the next period
    days_left: int


def anniversary(start: date, years: int) -> date:
    """The start date `years` later; Feb 29 falls on Feb 28 in a year without one."""
    try:
        return start.replace(year=start.year + years)
    except ValueError:
        return start.replace(year=start.year + years, day=28)


def current_period_start(start: date, today: date) -> tuple[date, int]:
    """(start of the period today is in, how many years after the owner's start date)."""
    years = max(today.year - start.year, 0)
    while years > 0 and anniversary(start, years) > today:
        years -= 1
    return anniversary(start, years), years


class InsuranceStore:
    """Remembers the odometer at the start of a rolled-over period, in a small JSON file."""

    def __init__(self, data_dir: str | None):
        self.path = os.path.join(data_dir, STORE_FILE) if data_dir else None

    def load(self) -> dict:
        if not self.path:
            return {}
        try:
            with open(self.path, encoding="utf-8") as file:
                data = json.load(file)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save(self, data: dict) -> None:
        if not self.path:
            return
        try:
            with open(self.path, "w", encoding="utf-8") as file:
                json.dump(data, file)
        except OSError:
            pass  # the card still works this time; it just can't remember


def insurance_status(start: date | None, odometer_at_start: float | None, allowed_km: float | None,
                     odometer_km: float | None, today: date, store: InsuranceStore) -> InsuranceStatus | None:
    """None when the settings are incomplete, the start is in the future, or no odometer is known yet."""
    if start is None or odometer_at_start is None or not allowed_km or allowed_km <= 0 or odometer_km is None:
        return None
    if start > today:
        return None

    period_start, years = current_period_start(start, today)
    if years == 0:
        start_odometer = odometer_at_start
    else:
        start_odometer = _rolled_start_odometer(store, start, odometer_at_start, period_start, odometer_km)

    period_end = anniversary(start, years + 1)
    used = max(odometer_km - start_odometer, 0.0)
    used_share = used / allowed_km
    expected = (today - period_start).days / (period_end - period_start).days
    return InsuranceStatus(
        used_km=used, remaining_km=allowed_km - used, allowed_km=allowed_km, used_share=used_share,
        expected_share=expected, ahead=used_share - expected > AHEAD_MARGIN,
        period_start=period_start, period_end=period_end, days_left=(period_end - today).days)


def _rolled_start_odometer(store: InsuranceStore, start: date, odometer_at_start: float,
                           period_start: date, odometer_km: float) -> float:
    """The odometer at the start of a later period: the stored one, or this reading if it is the first."""
    settings = {"start": start.isoformat(), "odometer": odometer_at_start}
    saved = store.load()
    if saved.get("settings") != settings:
        saved = {}  # the owner changed the settings: the settings win
    if saved.get("period_start") == period_start.isoformat() and isinstance(saved.get("odometer_at_start"), (int, float)):
        return saved["odometer_at_start"]
    store.save({"settings": settings, "period_start": period_start.isoformat(), "odometer_at_start": odometer_km})
    return odometer_km
