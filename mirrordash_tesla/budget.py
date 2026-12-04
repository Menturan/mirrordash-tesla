"""The monthly request budget that paces Fleet API calls.

Every Fleet API request (status below 500) is billed, and Tesla's monthly discount covers only so much,
so the owner sets a number of requests per month. We poll as often as the car's activity deserves, and
slow down whenever the month's spending runs ahead of a straight line from 0 at the start of the month
to the limit at its end. Once the limit is reached we wait for the next month.
"""

import json
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .vehicle import Activity

# Seconds between polls with no pacing pressure. Driving changes fast and is what the owner watches;
# charging changes slowly (percent per few minutes); a parked car hardly changes; an asleep car stays
# asleep for a long time and every poll of it costs as much as any other.
BASE_INTERVALS = {
    Activity.DRIVING: 60,
    Activity.CHARGING: 120,
    Activity.PARKED: 300,
    Activity.ASLEEP: 900,
    Activity.UNKNOWN: 900,
}
# Early in the month a single request is a big share of "elapsed time", which would stretch absurdly.
# Treat the month as at least this far along when comparing.
MIN_ELAPSED_SHARE = 0.02
# Never slow down by more than this factor (the exhausted case is handled separately).
MAX_STRETCH = 10.0
STORE_FILE = "budget.json"


class Budget:
    def __init__(self, data_dir: str | None, monthly_limit: int, clock, tz: str = "UTC"):
        """`clock()` gives the current time (aware); a test passes its own."""
        self.path = os.path.join(data_dir, STORE_FILE) if data_dir else None
        self.monthly_limit = max(int(monthly_limit), 0)
        self.clock = clock
        try:
            self.tz = ZoneInfo(tz)
        except Exception:  # unknown zone name: UTC is a harmless fallback
            self.tz = ZoneInfo("UTC")
        self._month, self._used = self._load()
        self._roll()

    def _now(self) -> datetime:
        return self.clock().astimezone(self.tz)

    def _load(self) -> tuple[str | None, int]:
        if not self.path:
            return None, 0
        try:
            with open(self.path, encoding="utf-8") as file:
                data = json.load(file)
            return str(data["month"]), int(data["used"])
        except (OSError, ValueError, KeyError, TypeError):
            return None, 0

    def _save(self) -> None:
        if not self.path:
            return
        try:
            with open(self.path, "w", encoding="utf-8") as file:
                json.dump({"month": self._month, "used": self._used}, file)
        except OSError:
            pass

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

    def next_interval(self, activity: Activity) -> float:
        """Seconds until the next allowed poll."""
        start, following = self._month_bounds()
        if self.exhausted:
            return following.timestamp() - self._now().timestamp()  # real seconds, DST-safe
        base = BASE_INTERVALS.get(activity, BASE_INTERVALS[Activity.UNKNOWN])
        elapsed = (self._now().timestamp() - start.timestamp()) / (following.timestamp() - start.timestamp())
        spent = self.used / self.monthly_limit
        ratio = spent / max(elapsed, MIN_ELAPSED_SHARE)  # above 1: ahead of the straight-line plan
        return base * min(max(ratio, 1.0), MAX_STRETCH)
