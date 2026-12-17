"""Turns a VehicleState into the context the card's template draws. No I/O: the same state always gives the
same context, which is what the tests rely on."""

from dataclasses import replace
from datetime import date, datetime
from zoneinfo import ZoneInfo

from .insurance import InsuranceStore, insurance_status
from .units import convert_km, format_distance, format_number, format_rate, unit_label
from .vehicle import Activity, VehicleState

LOW_BATTERY = 20  # % below which the card warns
LOW_PRESSURE_BAR = 2.5  # a tyre below this is drawn in the error colour
OPEN_PARTS = ("doors", "windows", "trunk", "frunk")
SETUP_STEPS = ("Settings", "Public key", "Log in", "Register the app", "First reading")
SETUP_TOTAL = len(SETUP_STEPS)
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")  # English defaults


def _hero_class(dim: bool, charging: bool, low: bool) -> str:
    """The colour class of the big battery figure."""
    if dim:
        return "is-dim"
    return "is-charging" if charging else "is-low" if low else ""


class CardBuilder:
    def __init__(self, *, translate, language: str, tz: ZoneInfo, time_format: str, fahrenheit: bool, unit: str,
                 fields: set, clock, budget, show_api: bool, insurance_start: date | None,
                 insurance_odometer: float | None, insurance_allowed: float | None,
                 insurance_store: InsuranceStore, insurance_unreadable: bool = False):
        self.translate = translate  # looked up at call time: the mirror attaches its translate after __init__
        self.language, self.tz, self.time_format = language, tz, time_format
        self.fahrenheit, self.unit, self.fields = fahrenheit, unit, fields
        self.clock = clock
        self.budget = budget  # only read: the footer shows how much of the monthly API budget is used
        self.show_api = show_api  # the API counter belongs to the Fleet source only
        self.insurance_start = insurance_start
        self.insurance_odometer, self.insurance_allowed = insurance_odometer, insurance_allowed
        self.insurance_store = insurance_store
        self.insurance_unreadable = insurance_unreadable  # the settings hold a date or number that can't be read

    # ── Text and formatting ──
    def t(self, key: str, default: str, **values) -> str:
        return self.translate(key, default).format(**values)

    def clock_text(self, moment: datetime) -> str:
        local = moment.astimezone(self.tz)
        if self.time_format == "12h":
            return f"{local.hour % 12 or 12}:{local.minute:02d} {'AM' if local.hour < 12 else 'PM'}"
        return f"{local.hour:02d}:{local.minute:02d}"

    def moment_text(self, moment: datetime) -> str:
        """The clock time, with a short date ("Dec 4 09:30", sv "4 dec 09:30") when it is not today here."""
        local, today = moment.astimezone(self.tz), self.clock().astimezone(self.tz).date()
        time = self.clock_text(moment)
        if local.date() == today:
            return time
        month = self.t(f"month_{local.month}", MONTHS[local.month - 1])
        return self.t("date_time", "{month} {day} {time}", month=month, day=local.day, time=time)

    def temperature(self, celsius: float) -> str:
        value = celsius * 9 / 5 + 32 if self.fahrenheit else celsius
        return f"{format_number(value, 0, self.language)} °{'F' if self.fahrenheit else ''}"

    def number(self, value: float, decimals: int = 0) -> str:
        return format_number(value, decimals, self.language)

    # ── Contexts for widget.html ──
    def message(self, text: str, icon: str) -> dict:
        return {"text": text, "icon": icon}

    def progress(self, step: int, warning: bool) -> dict:
        """The setup bar: one class per segment ("d" done, "n" now, "x" now and a problem, "" later) and the
        label split around the step number, which the template draws in bold."""
        now = "x" if warning else "n"
        name = self.t(f"setup_step_{step}", SETUP_STEPS[step - 1])
        label = self.t("setup_step", "Step {n} of {total} · {name}", n="\0", total=SETUP_TOTAL, name=name)
        before, after = label.split("\0", 1)
        return {"segments": ["d" if i < step else now if i == step else "" for i in range(1, SETUP_TOTAL + 1)],
                "n": step, "before": before, "after": after}

    def login(self, url: str, qr: str) -> dict:
        return {
            "status": self.t("login_status", "Not connected"), "heading": self.t("login_heading", "Log in"),
            "text": self.t("login_text", "Connect the car to see charging and range here."),
            "open": self.t("login_open", "Or open"), "url": url, "qr": qr,
            "hint": self.t("login_hint", "Scan the QR code with your phone. You only do this once."),
        }

    def data(self, state: VehicleState, note: str | None = None) -> dict:
        """The card for `state`; `note` (a problem) replaces the status line and dims the values."""
        if note:  # what is old is not "charging at 7 kW, full at 14:40" any more
            state = replace(state, charging_power_kw=None, charge_rate_km_per_h=None, minutes_to_full=None, full_at=None)
        elif state.full_at is not None and state.full_at < self.clock():  # stale, or the clock was corrected
            state = replace(state, minutes_to_full=None, full_at=None)
        charging = state.activity == Activity.CHARGING
        low = state.battery_level is not None and state.battery_level < LOW_BATTERY and not charging
        dim = state.activity == Activity.ASLEEP or bool(note)
        return {
            "status": self._status(state, note), "dim": dim, "cls": _hero_class(dim, charging, low),
            "hero": self._hero(state, charging), "led": self._led(state),
            "low_message": self.t("low_battery", "Low battery") if low else None,
            "chips": self.chips(state), "stats": self.stats(state), "insurance": self.insurance(state, dim),
            "side_stats": self.side_stats(state), "tires": self.tires(state), "footer": self._footer(state),
        }

    def _status(self, state: VehicleState, note: str | None) -> dict | None:
        if note:
            return {"text": note, "icon": "triangle-alert", "cls": "err"}
        return self.status_line(state) if "status_line" in self.fields else None

    def _hero(self, state: VehicleState, charging: bool) -> dict:
        level = state.battery_level
        distance = self.number(convert_km(state.range_km, self.unit)) if state.range_km is not None else None
        return {"pct": str(level) if level is not None else "–", "range": distance,
                "unit": unit_label(self.unit), "rate": self._rate(state, charging)}

    def _rate(self, state: VehicleState, charging: bool) -> str | None:
        if "rate" in self.fields and charging and state.charge_rate_km_per_h is not None:
            return format_rate(state.charge_rate_km_per_h, self.unit, self.language)
        return None

    def _led(self, state: VehicleState) -> dict:
        limit = state.charge_limit if "charge_limit" in self.fields else None
        return {"fill": state.battery_level or 0, "limit": limit,
                "label": self.t("limit", "Limit {n} %", n=limit) if limit else None}

    def _footer(self, state: VehicleState) -> dict:
        updated = (self.t("updated", "Last updated {time}", time=self.moment_text(state.updated_at))
                   if state.updated_at else None)
        api = None
        if self.show_api:
            api = self.t("api_used", "API {used}/{limit}", used=self.number(self.budget.used),
                         limit=self.number(self.budget.monthly_limit))
        return {"updated": updated, "api": api, "api_error": self.show_api and self.budget.exhausted}

    def status_line(self, state: VehicleState) -> dict:
        t = self.t
        if state.activity == Activity.CHARGING:
            return {"text": self._charging_text(state), "icon": "zap", "cls": "is-charging"}
        if state.activity == Activity.DRIVING:
            return {"text": t("driving", "Driving"), "icon": None, "cls": "driving"}
        if state.activity == Activity.ASLEEP:
            return {"text": self._asleep_text(state), "icon": "moon", "cls": "asleep"}
        if state.activity == Activity.PARKED:
            return {"text": " · ".join([t("parked", "Parked"), *self._lock_text(state)]), "icon": None, "cls": ""}
        return {"text": t("no_data", "Waiting for the car's data"), "icon": None, "cls": "asleep"}

    def _lock_text(self, state: VehicleState) -> list[str]:
        """The lock state as one status word, or nothing when it is hidden or unknown."""
        if "locked" not in self.fields or state.locked is None:
            return []
        return [self.t("locked", "Locked") if state.locked else self.t("unlocked", "Unlocked")]

    def _charging_text(self, state: VehicleState) -> str:
        parts = [self.t("charging", "Charging")]
        if state.charging_power_kw is not None:
            parts.append(f"{self.number(state.charging_power_kw, 1)} kW")
        if state.full_at is not None:
            parts.append(self.t("full_at", "full {time}", time=self.moment_text(state.full_at)))
        return " · ".join(parts)

    def _asleep_text(self, state: VehicleState) -> str:
        if state.asleep_since:
            return self.t("asleep_since", "Asleep since {time}", time=self.moment_text(state.asleep_since))
        return self.t("asleep", "Asleep")

    def chips(self, state: VehicleState) -> list[dict]:
        chips = (self._lock_chip(state), self._toggle_chip("sentry", state.sentry_on, "eye", "Sentry"),
                 self._toggle_chip("climate", state.climate_on, "fan", "Climate"), self._open_chip(state))
        return [chip for chip in chips if chip]

    def _lock_chip(self, state: VehicleState) -> dict | None:
        if "locked" not in self.fields or state.locked is None:
            return None
        return {"icon": "lock" if state.locked else "lock-open",
                "text": self.t("locked", "Locked") if state.locked else self.t("unlocked", "Unlocked"), "cls": ""}

    def _toggle_chip(self, field: str, on: bool | None, icon: str, word: str) -> dict | None:
        """An on/off chip ("Sentry on" / "Sentry off"); the off one is drawn muted."""
        if field not in self.fields or on is None:
            return None
        text = self.t(f"{field}_on", f"{word} on") if on else self.t(f"{field}_off", f"{word} off")
        return {"icon": icon, "text": text, "cls": "" if on else "off"}

    def _open_chip(self, state: VehicleState) -> dict | None:
        if "open_parts" not in self.fields or not state.open_parts:
            return None
        parts = ", ".join(self.t(f"part_{p}", p) for p in state.open_parts if p in OPEN_PARTS)
        return {"icon": "triangle-alert", "text": self.t("open_parts", "Open: {parts}", parts=parts), "cls": "warn"}

    def stats(self, state: VehicleState) -> list[dict]:
        t, show = self.t, self.fields
        stats = []
        if "power" in show and state.charging_power_kw is not None:
            stats.append((t("label_power", "Power"), f"{self.number(state.charging_power_kw, 1)} kW"))
        if "time_to_full" in show and state.full_at is not None:
            stats.append((t("label_full", "Full"), self.moment_text(state.full_at)))
        if "inside_temp" in show and state.inside_temp_c is not None:
            stats.append((t("label_inside", "Inside"), self.temperature(state.inside_temp_c)))
        if "outside_temp" in show and state.outside_temp_c is not None:
            stats.append((t("label_outside", "Outside"), self.temperature(state.outside_temp_c)))
        return [{"label": label, "value": value} for label, value in stats]

    def side_stats(self, state: VehicleState) -> list[dict]:
        t, show = self.t, self.fields
        stats = []
        if "odometer" in show and state.odometer_km is not None:
            stats.append((t("label_odometer", "Odometer"), format_distance(state.odometer_km, self.unit, self.language)))
        if "software" in show and state.software_version:
            stats.append((t("label_software", "Software"), state.software_version))
        return [{"label": label, "value": value} for label, value in stats]

    def insurance(self, state: VehicleState, dim: bool) -> dict | None:
        if "insurance" not in self.fields:
            return None
        if self.insurance_unreadable:
            return {"hint": self.t("insurance_check_settings",
                                   "Insurance: check the start date and numbers in the settings")}
        today = self.clock().astimezone(self.tz).date()
        status = insurance_status(self.insurance_start, self.insurance_odometer, self.insurance_allowed,
                                  state.odometer_km, today, self.insurance_store)
        if status is None:
            return None
        left = format_distance(abs(status.remaining_km), self.unit, self.language)
        return {
            "label": self.t("label_insurance", "Insurance"),
            "value": self.t("insurance_left", "{value} left", value=left) if status.remaining_km >= 0
            else self.t("insurance_over", "{value} over", value=left),
            "of": self.t("insurance_of", "of {total}", total=self.number(convert_km(status.allowed_km, self.unit))),
            "fill": round(min(status.used_share, 1) * 100, 1), "marker": round(status.expected_share * 100, 1),
            "ahead": status.ahead, "cls": "is-warnline" if status.ahead else "is-dim" if dim else "is-ins",
        }

    def tires(self, state: VehicleState) -> dict | None:
        values = [state.tires.front_left, state.tires.front_right, state.tires.rear_left, state.tires.rear_right]
        if "tires" not in self.fields or all(v is None for v in values):
            return None
        return {"label": self.t("label_tires", "Tyre pressure (bar)"),
                "pressures": [self.number(v, 1) if v is not None else "–" for v in values],
                "low": [v is not None and v < LOW_PRESSURE_BAR for v in values]}
