"""Reading what the owner typed in the module's settings: forgiving, a bad value means "not set"."""

from datetime import date
from math import isfinite
from urllib.parse import urlsplit

from .units import KM_PER_MIL, KM_PER_MILE


def parse_date(text) -> date | None:
    try:
        return date.fromisoformat(str(text).strip())
    except ValueError:
        return None


def parse_float(value) -> float | None:
    """A number typed or saved in the settings, with a dot or a comma ("12345,5"); empty or bad is None."""
    if isinstance(value, str):
        value = value.strip().replace(",", ".")
    try:
        number = float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None
    return number if number is None or isfinite(number) else None


def parse_positive_int(value, default: int) -> int:
    """A whole number above zero (also "900" or 900.0); anything else (None, "", "abc", 4500.5, inf, True) is
    `default`."""
    if isinstance(value, bool):
        return default
    try:
        number = float(value)
        return int(number) if number > 0 and number == int(number) else default
    except (TypeError, ValueError, OverflowError):
        return default


def to_km(value: float, unit: str) -> float:
    """The inverse of units.convert_km: what the owner typed in the card's unit, as kilometres."""
    return value * {"miles": KM_PER_MILE, "mil": KM_PER_MIL}.get(unit, 1.0)


def parse_domain(text) -> str:
    """The host name in what was typed for the Domain: "Name.GitHub.io", "http://name.github.io/callback" and
    "https://name.github.io/" all give "name.github.io" (lower case, no scheme, port or path); nothing usable is ""."""
    text = str(text or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "//" + text
    try:
        return urlsplit(text).hostname or ""
    except ValueError:
        return ""
