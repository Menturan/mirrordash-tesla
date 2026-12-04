"""Reading what the owner typed in the module's settings: forgiving, a bad value means "not set"."""

from datetime import date

from .units import KM_PER_MIL, KM_PER_MILE


def parse_date(text) -> date | None:
    try:
        return date.fromisoformat(str(text).strip())
    except ValueError:
        return None


def parse_float(value) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def to_km(value: float, unit: str) -> float:
    """The inverse of units.convert_km: what the owner typed in the card's unit, as kilometres."""
    return value * {"miles": KM_PER_MILE, "mil": KM_PER_MIL}.get(unit, 1.0)
