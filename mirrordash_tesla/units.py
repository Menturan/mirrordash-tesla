"""Distance units for the card: kilometres, miles, or the Scandinavian "mil" (1 mil = 10 km).

Everything inside the module is kilometres; these functions only decide how a number is shown.
"""

import math

KM_PER_MILE = 1.609344
KM_PER_MIL = 10.0
NARROW_NO_BREAK_SPACE = " "

UNITS = ("km", "miles", "mil")
LABELS = {"km": "km", "miles": "mi", "mil": "mil"}
RATE_LABELS = {"km": "km/h", "miles": "mi/h", "mil": "mil/h"}


def resolve_unit(setting: str | None, globals_: dict | None) -> str:
    """The unit to show. "mirror" (or anything unknown) follows the mirror's own distance_unit."""
    if setting in UNITS:
        return setting
    mirror = (globals_ or {}).get("distance_unit")
    return "miles" if mirror == "miles" else "km"


def convert_km(km: float, unit: str) -> float:
    if unit == "miles":
        return km / KM_PER_MILE
    if unit == "mil":
        return km / KM_PER_MIL
    return km


def unit_label(unit: str) -> str:
    return LABELS.get(unit, "km")


def _round_half_up(value: float) -> int:
    """Python's round() rounds 0.5 to the even number; a distance of 2.5 should read 3."""
    return math.floor(value + 0.5)


def format_number(value: float, decimals: int, language: str) -> str:
    """Grouped and with the language's separators: sv "1 234,5" (narrow space, comma), en "1,234.5"."""
    factor = 10 ** decimals
    rounded = _round_half_up(abs(value) * factor) / factor
    text = f"{rounded:,.{decimals}f}"  # en style: "1,234.5"
    if language == "sv":
        text = text.replace(",", NARROW_NO_BREAK_SPACE).replace(".", ",")
    return ("-" if value < 0 and rounded else "") + text


def format_distance(km: float, unit: str, language: str) -> str:
    """"1 234 km", "767 mi", "31 mil": always whole numbers, a distance on a card needs no more."""
    return f"{format_number(convert_km(km, unit), 0, language)} {unit_label(unit)}"


def format_rate(km_per_h: float, unit: str, language: str) -> str:
    """Range added per hour of charging: "+ 38 km/h", "+ 24 mi/h", "+ 3,8 mil/h".
    Mil gets a decimal because the values are small (a whole number would show 4 for 3.8)."""
    decimals = 1 if unit == "mil" else 0
    return f"+ {format_number(convert_km(km_per_h, unit), decimals, language)} {RATE_LABELS.get(unit, 'km/h')}"
