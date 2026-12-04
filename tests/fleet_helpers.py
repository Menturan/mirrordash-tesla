"""Shared fakes for the Fleet tests: one fixed clock and the mirror's Answer."""

from datetime import UTC, datetime, timedelta
from email.message import Message
from unittest.mock import AsyncMock

NOW = datetime(2026, 6, 10, 10, 30, tzinfo=UTC)  # mid-morning, mid-month, away from every boundary


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


class Answer(tuple):
    """What the mirror's fetch_json gives: (data, error) and .headers."""

    def __new__(cls, data=None, error=None, headers=None):
        answer = super().__new__(cls, (data, error))
        answer.headers = Message()
        for key, value in (headers or {}).items():
            answer.headers[key] = value
        return answer


def fetch(*answers):
    return AsyncMock(side_effect=list(answers))
