"""The catalog of what the card can show besides the battery and the range (which are always there).

config_schema.json's "fields" setting lists these keys; a test keeps the two in sync. `title` is the admin
page's checkbox text (English only), `default` whether it is ticked until the owner chooses.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Field:
    key: str
    title: str
    default: bool


CATALOG: tuple[Field, ...] = (
    Field("status_line", "Status line", True),
    Field("charge_limit", "Charge limit", True),
    Field("rate", "Charging speed (distance added per hour)", True),
    Field("power", "Charging power", True),
    Field("time_to_full", "Time when fully charged", True),
    Field("locked", "Locked / unlocked", True),
    Field("sentry", "Sentry mode", True),
    Field("climate", "Climate on / off", True),
    Field("inside_temp", "Temperature inside", True),
    Field("outside_temp", "Temperature outside", True),
    Field("insurance", "Insurance mileage", True),
    Field("tires", "Tyre pressure", True),
    Field("odometer", "Odometer", True),
    Field("software", "Software version", False),
    Field("open_parts", "Open doors and windows", False),
)

KEYS = tuple(f.key for f in CATALOG)
DEFAULTS = [f.key for f in CATALOG if f.default]
