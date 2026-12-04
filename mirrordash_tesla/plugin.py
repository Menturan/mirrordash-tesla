import asyncio
import html
import logging
import socket
import tempfile
from dataclasses import fields as dataclass_fields
from dataclasses import replace
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import segno
from fastapi import APIRouter  # on the mirror already: not in pyproject's dependencies
from fastapi.responses import HTMLResponse, RedirectResponse

from .budget import Budget
from .fields import DEFAULTS
from .fleet.auth import AUDIENCE_EU, AUDIENCE_NA, LOGIN_NEEDED, TeslaAuth, now_utc
from .fleet.partner import PartnerRegistration
from .fleet.source import TeslaSource
from .hass.source import fetch_state
from .insurance import InsuranceStore, insurance_status
from .state_store import StateStore
from .units import KM_PER_MIL, KM_PER_MILE, _number, convert_km, format_distance, format_rate, resolve_unit, unit_label
from .vehicle import Activity, Tires, VehicleState

logger = logging.getLogger("mirrordash.modules.mirrordash_tesla")

LOW_BATTERY = 20  # % below which the card warns
LOW_PRESSURE_BAR = 2.5  # a tyre below this is drawn in the error colour
PROBLEM_RETRY = Activity.PARKED  # after a failed poll: wait as long as for a parked car (pacing-aware)
PARTNER_RETRY_SECONDS = 600  # a failed partner registration is tried again this often, not at every render
PREVIEW_PREFIX = "my_tesla"  # the preview's sample answers belong to this entity prefix
CHARGING_FIGURES = ("charging_power_kw", "charge_rate_km_per_h", "minutes_to_full")
OPEN_PARTS = ("doors", "windows", "trunk", "frunk")


def mirror_address() -> str:
    """The mirror's address on the home network, for the phone that scans the login code: not every phone finds
    mirrordash.local. Connecting a UDP socket sends nothing, it only picks the way out (and so the address)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 80))  # TEST-NET-1: never reached, any address outside works
            return s.getsockname()[0]
        except OSError:
            return "mirrordash.local"  # no network yet


def qr_svg(text: str) -> str:
    """A QR code as an inline SVG that scales with its box, dark on light: every phone's camera reads that."""
    return segno.make(text, error="m").svg_inline(dark="#000", light="#fff", border=2, omitsize=True)


def to_km(value: float, unit: str) -> float:
    """The inverse of units.convert_km: what the owner typed in the card's unit, as kilometres."""
    return value * {"miles": KM_PER_MILE, "mil": KM_PER_MIL}.get(unit, 1.0)


def merge_asleep(new: VehicleState, previous: VehicleState | None) -> VehicleState:
    """A sleeping car keeps its last known values: whatever the source left empty comes from the previous state
    (Home Assistant marks values unavailable while the car sleeps). Charging figures are never carried over."""
    if previous is None or new.activity != Activity.ASLEEP:
        return new
    values = {f.name: getattr(previous, f.name) for f in dataclass_fields(VehicleState)
              if getattr(new, f.name) is None
              and f.name not in ("tires", "asleep_since", "open_parts", *CHARGING_FIGURES)}
    tires = Tires(*(n if n is not None else p for n, p in zip(
        (new.tires.front_left, new.tires.front_right, new.tires.rear_left, new.tires.rear_right),
        (previous.tires.front_left, previous.tires.front_right, previous.tires.rear_left, previous.tires.rear_right))))
    return replace(new, **values, tires=tires, open_parts=new.open_parts or previous.open_parts,
                   charging_power_kw=None, charge_rate_km_per_h=None, minutes_to_full=None)


def pick_vehicle(vehicles: list[dict], wanted: str) -> dict | None:
    """The car whose VIN or name is `wanted` (case-insensitive); the first one when nothing is wanted."""
    wanted = wanted.strip().lower()
    if not wanted:
        return vehicles[0] if vehicles else None
    for vehicle in vehicles:
        if wanted in ((vehicle.get("vin") or "").lower(), (vehicle.get("display_name") or "").lower()):
            return vehicle
    return None


def _date(text) -> date | None:
    try:
        return date.fromisoformat(str(text).strip())
    except ValueError:
        return None


def _float(value) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def page(text: str) -> HTMLResponse:
    """The little page the login callback shows in the phone's browser: no scripts, no assets."""
    body = (f'<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>Tesla</title><body style="font-family:sans-serif;max-width:30em;margin:3em auto;padding:0 1em">'
            f'<h1>Tesla</h1><p>{html.escape(text)}</p></body>')
    return HTMLResponse(body)


class TeslaModule:
    keep_running = False  # the card waits for someone in front of the mirror: no Fleet calls (and no cost) at night

    def __init__(self, config, clock=now_utc):  # clock: a test passes its own
        self.config = config
        self.name = "mirrordash_tesla"
        self.interval = config.get("interval", 30)
        self.changed = asyncio.Event()  # set: render() again at once, not at the next interval
        self.clock = clock
        self.preview = config.get("preview", False)  # the admin page's preview: its sample answers, no login
        self.api_path = config.get("api_path", "")

        # ── Global settings ──
        globals_ = config.get("globals", {})
        self.language = globals_.get("language", "en")
        self.time_format = globals_.get("time_format", "24h")
        self.fahrenheit = globals_.get("temperature_unit") == "F"
        try:
            self.tz = ZoneInfo(globals_.get("timezone", "UTC"))
        except Exception:  # unknown zone name
            self.tz = ZoneInfo("UTC")

        # ── What to show ──
        self.unit = resolve_unit(config.get("unit"), globals_)
        self.fields = set(config.get("fields", DEFAULTS))
        self.insurance_start = _date(config.get("insurance_start", ""))
        odometer, allowed = _float(config.get("insurance_odometer")), _float(config.get("insurance_allowed"))
        self.insurance_odometer = None if odometer is None else to_km(odometer, self.unit)
        self.insurance_allowed = None if allowed is None else to_km(allowed, self.unit)

        # ── Saved files ── data_dir is kept and backed up; without one (a test) a throwaway folder
        data_dir = config.get("data_dir") or tempfile.mkdtemp(prefix="mirrordash_tesla_")
        self.store = StateStore(data_dir)
        self.insurance_store = InsuranceStore(data_dir)
        self.state, self.next_poll_at = self.store.load()  # last known values survive a restart
        self.problem: str | None = None  # of the last poll: a source.problem, "vehicle_missing" or "no_vehicle"
        self.partner_problem: str | None = None
        self.partner_retry_at: datetime | None = None

        # ── Sources ── the mirror's fetch_json is added after __init__: every call goes through a lambda
        self.source_kind = config.get("source", "fleet")
        self.client_id = config.get("client_id", "").strip()
        self.client_secret = config.get("client_secret", "").strip()
        self.domain = config.get("domain", "").strip().removeprefix("https://").strip("/")
        self.vehicle_wanted = config.get("vehicle", "")
        self.pasted = config.get("auth_response", "").strip()
        self.budget = Budget(data_dir, config.get("monthly_requests", 4500), lambda: self.clock(),
                             globals_.get("timezone", "UTC"))
        audience = AUDIENCE_NA if config.get("region", "eu") == "na" else AUDIENCE_EU
        fetch = lambda *args, **kwargs: self.fetch_json(*args, **kwargs)  # noqa: E731
        self.auth = TeslaAuth(data_dir, self.client_id, self.client_secret, f"https://{self.domain}/callback",
                              fetch, audience, lambda: self.clock())
        self.partner = PartnerRegistration(data_dir, self.auth, fetch, lambda: self.clock())
        self.source = TeslaSource(fetch, self.auth.access_token, audience, on_request=self.budget.record,
                                  on_unauthorized=self.auth.forget_access_token, clock=lambda: self.clock())
        if self.preview:  # the sample answers stand in for a login
            self.auth.state["refresh_token"] = "preview"
        self.hass_url = config.get("url", "").strip()
        self.hass_token = config.get("token", "").strip()
        self.hass_prefix = config.get("prefix", "").strip()

        # ── Your own web address ── the Tesla login
        self.router = APIRouter()
        self.router.get("/login")(self.login)
        self.router.get("/callback")(self.callback)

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
        return f"{_number(value, 0, self.language)} °{'F' if self.fahrenheit else ''}"

    def number(self, value: float, decimals: int = 0) -> str:
        return _number(value, decimals, self.language)

    # ── Logging in ──
    def login_address(self) -> str:
        return f"http://{mirror_address()}{self.api_path}/login"

    async def login(self):
        """GET <api_path>/login: on to Tesla's login page. Open to the home network, but it only redirects."""
        if not (self.client_id and self.client_secret and self.domain):
            return page("Set up the module first: enter the client ID, client secret and domain in its settings.")
        callback = f"http://{mirror_address()}{self.api_path}/callback"
        return RedirectResponse(self.auth.start_login(callback), status_code=302)

    async def callback(self, code: str = "", state: str = "", error: str = ""):
        """GET <api_path>/callback?code=…&state=…: Tesla's answer, passed on by the callback page on the domain."""
        if error or not code:
            return page("Tesla did not log you in. Go back and try again from the mirror's login address.")
        problem = await self.auth.handle_callback(code, state or None)
        if problem:
            logger.warning("Tesla login failed: %s", problem)  # never the code or a token
            return page("The login did not work (it may be old or already used). Open the login address on the "
                        "mirror again.")
        await self.ensure_partner(force=True)
        self.next_poll_at = None
        self.changed.set()
        if self.partner_problem:
            return page(f"Logged in to Tesla, but registering your app failed. {self.partner_problem}")
        return page("Logged in to Tesla. You can close this page: the mirror shows your car now.")

    async def ensure_partner(self, force: bool = False) -> bool:
        """The app's one-time registration with Tesla. A failure is tried again every few minutes."""
        now = self.clock()
        if self.partner.registered(self.domain):
            self.partner_problem = None
            return True
        if not force and self.partner_retry_at and now < self.partner_retry_at:
            return False
        self.partner_problem = await self.partner.ensure(self.domain)
        self.partner_retry_at = now + timedelta(seconds=PARTNER_RETRY_SECONDS) if self.partner_problem else None
        return self.partner_problem is None

    # ── What the card shows ──
    async def render(self) -> str:
        if self.source_kind == "hass":
            return await self.render_hass()
        return await self.render_fleet()

    async def render_fleet(self) -> str:
        if not self.preview and not (self.client_id and self.client_secret and self.domain):
            return self.message(self.t("setup_fleet", "Set up Tesla in the module's settings: client ID, client "
                                       "secret and domain."), "settings")
        if self.pasted and not self.preview:
            await self.auth.use_pasted(self.pasted)  # a code already used makes no call
        if not self.auth.logged_in:
            return self.login_card()
        if not self.preview and not await self.ensure_partner():
            return self.message(self.partner_problem or "", "triangle-alert")
        if self.budget.exhausted:
            note = self.t("budget_exhausted", "Monthly budget used up – showing the last known values")
            return self.data_card(note) if self.state else self.message(note, "triangle-alert")
        await self.poll_if_due()
        if not self.auth.logged_in:  # Tesla refused the refresh token: a new login is the only way on
            return self.login_card()
        note = self.fleet_note()
        if self.state is None:
            return self.message(note or self.t("no_data", "Waiting for the car's data"), "cloud-off")
        return self.data_card(note)

    def fleet_note(self) -> str | None:
        """What went wrong at the last poll, as a line for the card."""
        if self.problem == "vehicle_missing":
            return self.t("vehicle_missing", "No car named or with VIN “{vehicle}” on this account.",
                          vehicle=self.vehicle_wanted)
        if self.problem == "no_vehicle":
            return self.t("no_vehicle", "No car on this Tesla account.")
        if self.problem:
            return self.t("unreachable", "Can't reach Tesla – showing the last known values")
        return None

    async def poll_if_due(self) -> None:
        """Asks Tesla only when the budget's pace says so; between polls the card is redrawn from the last state."""
        now = self.clock()
        if self.next_poll_at and now < self.next_poll_at:
            return
        vehicles = await self.source.list_vehicles()
        vehicle = pick_vehicle(vehicles, self.vehicle_wanted) if vehicles is not None else None
        if vehicles is None:
            self.problem = self.source.problem or "unavailable"
        elif vehicle is None:
            self.problem = "vehicle_missing" if self.vehicle_wanted.strip() else "no_vehicle"
        else:
            new = await self.source.read(vehicle, self.state)
            self.problem = self.source.problem
            self.state = merge_asleep(new, self.state)
        activity = self.state.activity if self.state and not self.problem else PROBLEM_RETRY
        wait = self.budget.next_interval(activity)
        self.next_poll_at = now + timedelta(seconds=wait)
        if self.source.busy_until and self.source.busy_until > self.next_poll_at:
            self.next_poll_at = self.source.busy_until
        self.store.save(self.state, self.next_poll_at)

    async def render_hass(self) -> str:
        url, token, prefix = ((self.hass_url or "http://homeassistant.local:8123", "preview", PREVIEW_PREFIX)
                              if self.preview else (self.hass_url, self.hass_token, self.hass_prefix))
        if not (url and token and prefix):
            return self.message(self.t("setup_hass", "Set up Tesla in the module's settings: Home Assistant "
                                       "address, token and entity prefix."), "settings")
        state, problem = await fetch_state(self.fetch_json, url, token, prefix, self.state, self.clock())
        note = None
        if problem:
            note = self.hass_note(problem, prefix)
        else:
            self.state = merge_asleep(state, self.state)
            self.store.save(self.state, None)
        if self.state is None:
            return self.message(note, "cloud-off")
        return self.data_card(note)

    def hass_note(self, problem, prefix: str) -> str:
        if problem.key == "rejected":
            return self.t("hass_rejected", "Home Assistant rejected the token. Check it in the module's settings.")
        if problem.key == "offline":
            return self.t("hass_offline", "Can't reach Home Assistant.")
        if problem.key == "no_entities":
            text = self.t("hass_no_entities", "No Tesla found with the prefix “{prefix}”.", prefix=prefix)
            if problem.candidates:
                text += " " + self.t("hass_candidates", "Did you mean: {list}?", list=", ".join(problem.candidates[:5]))
            return text
        return self.t("hass_error", "Couldn't read Home Assistant.")

    # ── Cards ──
    def message(self, text: str, icon: str) -> str:
        return self.render_template("widget.html", kind="message", message={"text": text, "icon": icon})

    def login_card(self) -> str:
        url = self.login_address()
        login = {
            "status": self.t("login_status", "Not connected"), "heading": self.t("login_heading", "Log in"),
            "text": self.t("login_text", "Connect the car to see charging and range here."),
            "open": self.t("login_open", "Or open"), "url": url, "qr": qr_svg(url),
            "hint": self.t("login_hint", "Scan the QR code with your phone. You only do this once."),
        }
        return self.render_template("widget.html", kind="login", login=login)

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

    def data_card(self, note: str | None = None) -> str:
        """The card for self.state; `note` (a problem) replaces the status line and dims the values."""
        state, t = self.state, self.t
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
        card = {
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
                       if self.source_kind == "fleet" else None,
                       "api_error": self.source_kind == "fleet" and self.budget.exhausted},
        }
        return self.render_template("widget.html", kind="data", card=card)
