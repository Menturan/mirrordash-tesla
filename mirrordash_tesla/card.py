"""Turns a VehicleState into the context the card's template draws. No I/O: the same state always gives the
same context, which is what the tests rely on."""

from dataclasses import replace
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .insurance import InsuranceStore, insurance_status
from .units import convert_km, format_distance, format_number, format_rate, unit_label
from .vehicle import Activity, VehicleState

LOW_BATTERY = 20  # % below which the card warns
LOW_PRESSURE_BAR = 2.5  # a tyre below this is drawn in the error colour
OPEN_PARTS = ("doors", "windows", "trunk", "frunk")


class CardBuilder:
    def __init__(self, *, translate, language: str, tz: ZoneInfo, time_format: str, fahrenheit: bool, unit: str,
                 fields: set, clock, budget, show_api: bool, insurance_start: date | None,
                 insurance_odometer: float | None, insurance_allowed: float | None,
                 insurance_store: InsuranceStore):
        self.translate = translate  # looked up at call time: the mirror attaches its translate after __init__
        self.language, self.tz, self.time_format = language, tz, time_format
        self.fahrenheit, self.unit, self.fields = fahrenheit, unit, fields
        self.clock = clock
        self.budget = budget  # only read: the footer shows how much of the monthly API budget is used
        self.show_api = show_api  # the API counter belongs to the Fleet source only
        self.insurance_start = insurance_start
        self.insurance_odometer, self.insurance_allowed = insurance_odometer, insurance_allowed
        self.insurance_store = insurance_store

    # ── Text and formatting ──
    def t(self, key: str, default: str, **values) -> str:
        return self.translate(key, default).format(**values)

    def clock_text(self, moment: datetime) -> str:
        local = moment.astimezone(self.tz)
        if self.time_format == "12h":
            return f"{local.hour % 12 or 12}:{local.minute:02d} {'AM' if local.hour < 12 else 'PM'}"
        return f"{local.hour:02d}:{local.minute:02d}"

    def temperature(self, celsius: float) -> str:
        value = celsius * 9 / 5 + 32 if self.fahrenheit else celsius
        return f"{format_number(value, 0, self.language)} °{'F' if self.fahrenheit else ''}"

    def number(self, value: float, decimals: int = 0) -> str:
        return format_number(value, decimals, self.language)

    # ── Contexts for widget.html ──
    def message(self, text: str, icon: str) -> dict:
        return {"text": text, "icon": icon}

    def login(self, url: str, qr: str) -> dict:
        return {
            "status": self.t("login_status", "Not connected"), "heading": self.t("login_heading", "Log in"),
            "text": self.t("login_text", "Connect the car to see charging and range here."),
            "open": self.t("login_open", "Or open"), "url": url, "qr": qr,
            "hint": self.t("login_hint", "Scan the QR code with your phone. You only do this once."),
        }

    def data(self, state: VehicleState, note: str | None = None) -> dict:
        """The card for `state`; `note` (a problem) replaces the status line and dims the values."""
        t = self.t
        if note:  # what is old is not "charging at 7 kW, full at 14:40" any more
            state = replace(state, charging_power_kw=None, charge_rate_km_per_h=None, minutes_to_full=None)
        charging = state.activity == Activity.CHARGING
        low = state.battery_level is not None and state.battery_level < LOW_BATTERY and not charging
        dim = state.activity == Activity.ASLEEP or bool(note)
        level = state.battery_level
        limit = state.charge_limit if "charge_limit" in self.fields else None
        hero_cls = "is-dim" if dim else "is-charging" if charging else "is-low" if low else ""
        rate = (format_rate(state.charge_rate_km_per_h, self.unit, self.language)
                if "rate" in self.fields and charging and state.charge_rate_km_per_h is not None else None)
        status = ({"text": note, "icon": "triangle-alert", "cls": "err"} if note
                  else self.status_line(state) if "status_line" in self.fields else None)
        used, api_limit = self.budget.used, self.budget.monthly_limit
        return {
            "status": status, "dim": dim, "cls": hero_cls,
            "hero": {"pct": str(level) if level is not None else "–",
                     "range": self.number(convert_km(state.range_km, self.unit)) if state.range_km is not None else None,
                     "unit": unit_label(self.unit), "rate": rate},
            "led": {"fill": level or 0, "limit": limit,
                    "label": t("limit", "Limit {n} %", n=limit) if limit else None},
            "low_message": t("low_battery", "Low battery") if low else None,
            "chips": self.chips(state), "stats": self.stats(state), "insurance": self.insurance(state, dim),
            "side_stats": self.side_stats(state), "tires": self.tires(state),
            "footer": {"updated": t("updated", "Last updated {time}", time=self.clock_text(state.updated_at))
                       if state.updated_at else None,
                       "api": t("api_used", "API {used}/{limit}", used=self.number(used), limit=self.number(api_limit))
                       if self.show_api else None,
                       "api_error": self.show_api and self.budget.exhausted},
        }

    def status_line(self, state: VehicleState) -> dict:
        t, show = self.t, self.fields
        lock = None
        if "locked" in show and state.locked is not None:
            lock = t("locked", "Locked") if state.locked else t("unlocked", "Unlocked")
        if state.activity == Activity.CHARGING:
            parts = [t("charging", "Charging")]
            if state.charging_power_kw is not None:
                parts.append(f"{self.number(state.charging_power_kw, 1)} kW")
            if state.minutes_to_full is not None:
                parts.append(t("full_at", "full {time}", time=self.clock_text(
                    self.clock() + timedelta(minutes=state.minutes_to_full))))
            return {"text": " · ".join(parts), "icon": "zap", "cls": "is-charging"}
        if state.activity == Activity.DRIVING:
            return {"text": t("driving", "Driving"), "icon": None, "cls": "driving"}
        if state.activity == Activity.ASLEEP:
            text = (t("asleep_since", "Asleep since {time}", time=self.clock_text(state.asleep_since))
                    if state.asleep_since else t("asleep", "Asleep"))
            return {"text": text, "icon": "moon", "cls": "asleep"}
        if state.activity == Activity.PARKED:
            return {"text": " · ".join([t("parked", "Parked"), *([lock] if lock else [])]), "icon": None, "cls": ""}
        return {"text": t("no_data", "Waiting for the car's data"), "icon": None, "cls": "asleep"}

    def chips(self, state: VehicleState) -> list[dict]:
        t, show = self.t, self.fields
        chips = []
        if "locked" in show and state.locked is not None:
            chips.append({"icon": "lock" if state.locked else "lock-open",
                          "text": t("locked", "Locked") if state.locked else t("unlocked", "Unlocked"), "cls": ""})
        if "sentry" in show and state.sentry_on is not None:
            chips.append({"icon": "eye", "text": t("sentry_on", "Sentry on") if state.sentry_on
                          else t("sentry_off", "Sentry off"), "cls": "" if state.sentry_on else "off"})
        if "climate" in show and state.climate_on is not None:
            chips.append({"icon": "fan", "text": t("climate_on", "Climate on") if state.climate_on
                          else t("climate_off", "Climate off"), "cls": "" if state.climate_on else "off"})
        if "open_parts" in show and state.open_parts:
            parts = ", ".join(t(f"part_{p}", p) for p in state.open_parts if p in OPEN_PARTS)
            chips.append({"icon": "triangle-alert", "text": t("open_parts", "Open: {parts}", parts=parts),
                          "cls": "warn"})
        return chips

    def stats(self, state: VehicleState) -> list[dict]:
        t, show = self.t, self.fields
        stats = []
        if "power" in show and state.charging_power_kw is not None:
            stats.append((t("label_power", "Power"), f"{self.number(state.charging_power_kw, 1)} kW"))
        if "time_to_full" in show and state.minutes_to_full is not None:
            stats.append((t("label_full", "Full"), self.clock_text(
                self.clock() + timedelta(minutes=state.minutes_to_full))))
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
