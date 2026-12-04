"""The monthly request budget that paces Fleet API calls.

Only `vehicle_data` requests are billable and counted (also a 408 from it); the vehicle list is believed to
be free (see fleet/poller.py) and is never recorded. The owner sets a number of requests per month. The poller
reads as often as the car's activity deserves (its base spacing), and spacing() stretches that whenever the
month's spending runs ahead of a straight line from 0 at the start of the month to the limit at its end: then
the remaining seconds are divided by the remaining requests, so continuous polling can never use the budget up
before the month ends. Once the limit is reached we wait for the next month.
"""

import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import jsonfile

STORE_FILE = "budget.json"


class Budget:
    def __init__(self, data_dir: str | None, monthly_limit: int, clock, tz: str = "UTC"):
        """`clock()` gives the current time (aware); a test passes its own."""
        self.path = os.path.join(data_dir, STORE_FILE) if data_dir else None
        self.monthly_limit = max(int(monthly_limit), 0)
        self.clock = clock
        try:
            self.tz = ZoneInfo(tz)
        except (ZoneInfoNotFoundError, ValueError):  # unknown zone name: UTC is a harmless fallback
            self.tz = ZoneInfo("UTC")
        self._month, self._used = self._load()
        self._roll()

    def _now(self) -> datetime:
        return self.clock().astimezone(self.tz)

    def _load(self) -> tuple[str | None, int]:
        data = jsonfile.load(self.path)
        try:
            return str(data["month"]), int(data["used"])
        except (ValueError, KeyError, TypeError):
            return None, 0

    def _save(self) -> None:
        jsonfile.save(self.path, {"month": self._month, "used": self._used})

    def _roll(self) -> None:
        """A new calendar month (in the mirror's time zone) starts again at zero."""
        month = self._now().strftime("%Y-%m")
        if month != self._month:
            self._month, self._used = month, 0
            self._save()

    def record(self, n: int = 1) -> None:
        self._roll()
        self._used += n
        self._save()

    @property
    def used(self) -> int:
        self._roll()
        return self._used

    @property
    def remaining(self) -> int:
        return max(self.monthly_limit - self.used, 0)

    @property
    def exhausted(self) -> bool:
        return self.used >= self.monthly_limit

    def _month_bounds(self) -> tuple[datetime, datetime]:
        now = self._now()
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        following = (start + timedelta(days=32)).replace(day=1)  # local midnight, so DST can't skew it
        return start, following

    def spacing(self, base: float) -> float:
        """Seconds until the next billable read: `base` while spending is at or behind the straight-line plan,
        else at least remaining seconds / remaining requests. Exhausted: the seconds until the next month."""
        start, following = self._month_bounds()
        now = self._now().timestamp()
        left = following.timestamp() - now  # real seconds, DST-safe
        if self.exhausted:
            return left
        elapsed = (now - start.timestamp()) / (following.timestamp() - start.timestamp())
        if self.used / self.monthly_limit <= elapsed:
            return base
        return max(base, left / self.remaining)
