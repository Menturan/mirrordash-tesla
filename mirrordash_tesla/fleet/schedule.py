"""What the poller remembers between polls (and across restarts): saved in state.json by StateStore."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta


def parse_time(text) -> datetime | None:
    """An ISO time as an aware datetime; one written without a zone is taken as UTC (the module writes UTC)."""
    try:
        moment = datetime.fromisoformat(text) if text else None
    except (TypeError, ValueError):
        return None
    return moment.replace(tzinfo=UTC) if moment and moment.tzinfo is None else moment


@dataclass(frozen=True)
class Schedule:
    next_read_at: datetime | None = None  # earliest next vehicle_data (None: nothing planned)
    last_attempt: datetime | None = None  # the last vehicle_data request sent, whatever it answered
    was_asleep: bool = False  # the last list said asleep/offline: the car may just have woken
    failures: int = 0  # vehicle_data requests in a row that Tesla answered with an error

    def to_dict(self) -> dict:
        return {"next_read_at": self.next_read_at.isoformat() if self.next_read_at else None,
                "last_attempt": self.last_attempt.isoformat() if self.last_attempt else None,
                "was_asleep": self.was_asleep, "failures": self.failures}

    @classmethod
    def from_dict(cls, data) -> Schedule:
        """Lenient: a missing key or a wrong type gives the default for that field (old files have none)."""
        data = data if isinstance(data, dict) else {}
        failures = data.get("failures")
        return cls(next_read_at=parse_time(data.get("next_read_at")), last_attempt=parse_time(data.get("last_attempt")),
                   was_asleep=data.get("was_asleep") is True,
                   failures=failures if isinstance(failures, int) and failures > 0 else 0)

    def sane(self, now: datetime, horizon: timedelta) -> Schedule:
        """A clock that was wrong when this was saved (a Pi booting with a wrong time) leaves times that never
        come: a read time more than `horizon` ahead is dropped (read at once), and so is an attempt in the future."""
        return replace(self, next_read_at=None if too_far(self.next_read_at, now, horizon) else self.next_read_at,
                       last_attempt=None if self.last_attempt and self.last_attempt > now else self.last_attempt)


def too_far(when: datetime | None, now: datetime, horizon: timedelta = timedelta(days=1)) -> bool:
    """Is `when` more than `horizon` (a day by default) ahead of `now`: a time a wrong clock left behind."""
    return when is not None and when - now > horizon
