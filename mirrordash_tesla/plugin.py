import asyncio
import logging
import tempfile
from dataclasses import replace
from datetime import datetime, timedelta
from math import ceil
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import (  # on the mirror already: not in pyproject's dependencies
    APIRouter,
    Request,
)
from fastapi.responses import RedirectResponse

from .budget import Budget
from .card import CardBuilder
from .fields import DEFAULTS
from .fleet.auth import AUDIENCE_EU, AUDIENCE_NA, TeslaAuth, now_utc
from .fleet.key_check import check_key
from .fleet.partner import PartnerRegistration, key_url
from .fleet.poller import (
    SUSPEND,
    Plan,
    after_read,
    plan_retry,
    plan_without_read,
    read_due_at,
)
from .fleet.schedule import Schedule, too_far
from .fleet.source import MAX_WAIT, TeslaSource
from .hass.source import fetch_state
from .insurance import InsuranceStore
from .login import from_home_network, mirror_address, page, qr_svg
from .parse import parse_date, parse_domain, parse_float, parse_positive_int, to_km
from .state_store import StateStore
from .units import resolve_unit
from .vehicle import Activity
from .vehicle_logic import merge_asleep, pick_vehicle

logger = logging.getLogger("mirrordash.modules.mirrordash_tesla")

PREVIEW_PREFIX = "my_tesla"  # the preview's sample answers belong to this entity prefix
DEFAULT_MONTHLY_REQUESTS = 4500
CALLBACK_WAIT = 20  # seconds the callback page waits for the login: the SDK wants an answer within 30
PREVIEW_FULL_IN = timedelta(hours=2, minutes=10)  # the preview's charging car is always this far from full
# What a partner problem says, English here and translated on the card by "partner_<key>"
PARTNER_TEXTS = {
    "unreachable": "Can't reach Tesla to register the app. Trying again later.",
    "no_token": "Tesla did not accept the client ID and secret. Check them in the settings.",
    "refused": "Tesla refused the registration (HTTP {code}). Is your public key reachable at {url} ?",
}
# What a failed public key check says, translated on the card by its key
KEY_TEXTS = {
    "key_missing": "No public key at {url} yet. Check the file is there and, on GitHub Pages, that .nojekyll is too.",
    "key_not_a_key": "The file at {url} is not a public key yet. Paste your public key into it.",
    "key_unreachable": "Can't reach {domain} to check the public key. Trying again soon.",
}
KEY_PROBLEM_KEYS = {"missing": "key_missing", "not_a_key": "key_not_a_key", "unreachable": "key_unreachable"}
KEY_RECHECK = 60  # seconds before a failed key check is made again
HOME_ONLY = "The Tesla login only works from your home network."


def unreadable_insurance(config, start, odometer, allowed) -> bool:
    """Something was typed for the insurance (a date, a number) that could not be read: 2026-02-31, "12 000"."""
    typed = lambda key: config.get(key) is not None and str(config.get(key)).strip() != ""
    return any(typed(key) and parsed is None for key, parsed in (
        ("insurance_start", start), ("insurance_odometer", odometer), ("insurance_allowed", allowed)))


def partner_words(problem) -> tuple[str, dict]:
    """(key into PARTNER_TEXTS, its values) for a PartnerProblem, never showing an internal word: a Tesla that
    can't be reached (offline, 5xx, 429, a bad answer) is not a refusal."""
    detail = problem.detail
    if detail in ("offline", "unavailable", "invalid") or detail.startswith(("http 5", "http 429")):
        return "unreachable", {}
    if problem.key == "no_token":
        return "no_token", {}
    return "refused", {"code": "401/403" if detail == "rejected" else detail.removeprefix("http "), "url": problem.url}


class TeslaModule:
    keep_running = False  # the card waits for someone in front of the mirror: no Fleet calls (and no cost) at night

    def __init__(self, config, clock=now_utc):  # clock: a test passes its own
        self.config = config
        self.name = "mirrordash_tesla"
        self.interval = config.get("interval", 30)
        self.animate = config.get("charging_animation", True)  # the endless charging pulse; off saves the Pi work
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
        except (ZoneInfoNotFoundError, ValueError):  # unknown zone name
            self.tz = ZoneInfo("UTC")

        # ── What to show ──
        self.unit = resolve_unit(config.get("unit"), globals_)
        self.fields = set(config.get("fields", DEFAULTS))
        self.insurance_start = parse_date(config.get("insurance_start", ""))
        odometer, allowed = parse_float(config.get("insurance_odometer")), parse_float(config.get("insurance_allowed"))
        self.insurance_odometer = None if odometer is None else to_km(odometer, self.unit)
        self.insurance_allowed = None if allowed is None else to_km(allowed, self.unit)
        # something typed that can't be read (2026-02-31, "12 000"): the card says so instead of hiding the row
        self.insurance_unreadable = unreadable_insurance(config, self.insurance_start, odometer, allowed)

        # ── Saved files ── data_dir is kept and backed up; without one (a test) a throwaway folder
        data_dir = config.get("data_dir") or tempfile.mkdtemp(prefix="mirrordash_tesla_")
        self.store = StateStore(data_dir)
        self.insurance_store = InsuranceStore(data_dir)
        self.state, self.next_poll_at = self.store.load()  # last known values survive a restart
        self.schedule = self.store.load_schedule()  # next read, last attempt, was asleep, failures: kept too
        self.problem: str | None = None  # of the last poll: a source.problem, "vehicle_missing" or "no_vehicle"
        self.partner_problem = None  # a PartnerProblem while registering the app fails
        self.login_task: asyncio.Task | None = None  # the latest callback's login, maybe still running
        self.login_tasks: set[asyncio.Task] = set()  # every login still running: a task nobody holds can be collected

        # ── Sources ── the mirror's fetch_json is added after __init__: every call goes through a lambda
        self.source_kind = config.get("source", "fleet")
        self.client_id = config.get("client_id", "").strip()
        self.client_secret = config.get("client_secret", "").strip()
        self.domain = parse_domain(config.get("domain", ""))
        self.key_passed = False  # the public key was found on the domain: not checked again while the module runs
        self.key_problem: str | None = None  # a KEY_PROBLEM_KEYS key of the last failed check
        self.key_checked_at = None  # when the last failed check was made
        self.vehicle_wanted = config.get("vehicle", "")
        self.vehicle_key, saved_wanted = self.store.load_vehicle()  # the car the saved values and schedule are of
        if saved_wanted is not None and saved_wanted != self.vehicle_wanted:  # the Car setting was changed
            self.state, self.schedule, self.next_poll_at, self.vehicle_key = None, Schedule(), None, None
        self.pasted = config.get("auth_response", "").strip()
        self.budget = Budget(data_dir, parse_positive_int(config.get("monthly_requests"), DEFAULT_MONTHLY_REQUESTS),
                             lambda: self.clock(),
                             globals_.get("timezone", "UTC"))
        audience = AUDIENCE_NA if config.get("region", "eu") == "na" else AUDIENCE_EU
        fetch = lambda *args, **kwargs: self.fetch_json(*args, **kwargs)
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

        # ── What the card draws ── translate is the mirror's and arrives after __init__: looked up at call time
        self.card = CardBuilder(
            translate=lambda key, default: self.translate(key, default), language=self.language, tz=self.tz,
            time_format=self.time_format, fahrenheit=self.fahrenheit, unit=self.unit, fields=self.fields,
            clock=lambda: self.clock(), budget=self.budget, show_api=self.source_kind == "fleet",
            insurance_start=self.insurance_start, insurance_odometer=self.insurance_odometer,
            insurance_allowed=self.insurance_allowed, insurance_store=self.insurance_store,
            insurance_unreadable=self.insurance_unreadable)

        # ── Your own web address ── the Tesla login
        self.router = APIRouter()
        self.router.get("/login")(self.login)
        self.router.get("/callback")(self.callback)

    def t(self, key: str, default: str, **values) -> str:
        return self.translate(key, default).format(**values)

    def partner_text(self, problem, translated: bool = True) -> str:
        """The owner's words for a PartnerProblem (the phone's callback page takes the English ones)."""
        key, values = partner_words(problem)
        default = PARTNER_TEXTS[key]
        return self.t(f"partner_{key}", default, **values) if translated else default.format(**values)

    # ── Logging in ──
    def login_address(self) -> str:
        return f"http://{mirror_address()}{self.api_path}/login"

    async def login(self, request: Request):
        """GET <api_path>/login: on to Tesla's login page. The core forwards it to anyone, so only the home
        network gets an answer; it only redirects."""
        if not from_home_network(request.client.host if request.client else None):
            return page(HOME_ONLY, 403)
        if not (self.client_id and self.client_secret and self.domain):
            return page("Set up the module first: enter the client ID, client secret and domain in its settings.")
        callback = f"http://{mirror_address()}{self.api_path}/callback"
        return RedirectResponse(self.auth.start_login(callback), status_code=302)

    async def callback(self, request: Request, code: str = "", state: str = "", error: str = ""):
        """GET <api_path>/callback?code=…&state=…: Tesla's answer, passed on by the callback page on the domain.
        The mirror's fetch_json waits while its screen is off, but the route must answer within the SDK's 30 s:
        the login runs as a task that goes on after a "finishes when the screen is on" answer. Home network only."""
        if not from_home_network(request.client.host if request.client else None):
            return page(HOME_ONLY, 403)
        if error or not code:
            return page("Tesla did not log you in. Go back and try again from the mirror's login address.")
        task = asyncio.ensure_future(self.finish_login(code, state or None))
        self.login_task = task
        self.login_tasks.add(task)
        task.add_done_callback(self.login_tasks.discard)
        try:
            return page(await asyncio.wait_for(asyncio.shield(task), CALLBACK_WAIT))
        except TimeoutError:
            return page("Tesla said yes. The mirror finishes logging in as soon as its screen is on – you can "
                        "close this page.")

    async def finish_login(self, code: str, state: str | None) -> str:
        """The token exchange and the app's registration; the words for the callback page. Never raises."""
        try:
            problem = await self.auth.handle_callback(code, state)
            if problem:
                logger.warning("Tesla login failed: %s", problem)  # never the code or a token
                return ("The login did not work (it may be old or already used). Open the login address on the "
                        "mirror again.")
            await self.ensure_partner(force=True)
            self.next_poll_at = None
            self.changed.set()
            if self.partner_problem:
                return ("Logged in to Tesla, but registering your app failed. "
                        + self.partner_text(self.partner_problem, translated=False))
            return "Logged in to Tesla. You can close this page: the mirror shows your car now."
        except Exception:  # a task's error would be seen by nobody
            logger.exception("Tesla login failed unexpectedly")
            return "The login did not work. Open the login address on the mirror again."

    async def ensure_partner(self, force: bool = False) -> bool:
        """The app's one-time registration with Tesla. A failure waits (10 minutes, doubling to 24 hours, kept
        over restarts) before the next try; a login (force) tries at once."""
        if self.partner.registered(self.domain):
            self.partner_problem = None
            return True
        retry_at = self.partner.retry_at(self.domain)
        if not force and retry_at and self.clock() < retry_at:
            self.partner_problem = self.partner.problem(self.domain)
            return False
        self.partner_problem = await self.partner.ensure(self.domain)
        return self.partner_problem is None

    # ── What the card shows ──
    async def render(self) -> str:
        if self.source_kind == "hass":
            return await self.render_hass()
        return await self.render_fleet()

    async def render_fleet(self) -> str:
        blocked = await self.fleet_blocker()
        if blocked is not None:
            return blocked
        await self.poll_if_due()
        if not self.auth.logged_in:  # Tesla refused the refresh token: a new login is the only way on
            return self.login_card(step=3)
        note = self.fleet_note()
        if self.state is None:
            return self.message(note or self.t("no_data", "Waiting for the car's data"), "cloud-off", step=5)
        return self.data_card(note)

    async def fleet_blocker(self) -> str | None:
        """The card to show instead of polling (setup, login, partner or budget), or None when we may poll."""
        blocked = await self.setup_blocker()
        if blocked is not None:
            return blocked
        if self.budget.exhausted:
            note = self.t("budget_exhausted", "Monthly budget used up – showing the last known values")
            return self.data_card(note) if self.state else self.message(note, "triangle-alert", step=5)
        return None

    async def setup_blocker(self) -> str | None:
        if not self.preview and not (self.client_id and self.client_secret and self.domain):
            return self.message(self.t("setup_fleet", "Set up Tesla in the module's settings: client ID, client "
                                       "secret and domain."), "settings", step=1)
        if self.pasted and not self.preview:
            await self.auth.use_pasted(self.pasted)  # a code already used makes no call
        if not self.auth.logged_in:
            return await self.key_blocker() or self.login_card(step=3)
        return await self.partner_blocker()

    async def key_blocker(self) -> str | None:
        """Before the login: a message when the public key is not on the domain yet, else None (the login card
        follows). Not checked in the preview, once the app is registered, or again after a pass; a failure is
        checked again after KEY_RECHECK seconds, in between the card repeats it."""
        if self.preview or self.key_passed or self.partner.registered(self.domain):
            return None
        now = self.clock()
        if self.key_checked_at is None or (now - self.key_checked_at).total_seconds() >= KEY_RECHECK:
            self.key_problem = await check_key(lambda *args, **kwargs: self.fetch(*args, **kwargs), self.domain)
            self.key_checked_at = self.clock()  # the fetch may have waited for the screen
            self.key_passed = self.key_problem is None
        if self.key_problem is None:
            return None
        key = KEY_PROBLEM_KEYS[self.key_problem]
        return self.message(self.t(key, KEY_TEXTS[key], url=key_url(self.domain), domain=self.domain),
                            "triangle-alert", step=2)

    async def partner_blocker(self) -> str | None:
        if not self.preview and not await self.ensure_partner():
            text = (self.partner_text(self.partner_problem) if self.partner_problem
                    else self.t("partner_waiting", "Waiting to register the app with Tesla. Trying again soon."))
            return self.message(text, "triangle-alert", step=4)
        return None

    def fleet_note(self) -> str | None:
        """What went wrong at the last poll, as a line for the card."""
        if self.problem == "vehicle_missing":
            return self.t("vehicle_missing", "No car named or with VIN “{vehicle}” on this account.",
                          vehicle=self.vehicle_wanted)
        if self.problem == "no_vehicle":
            return self.t("no_vehicle", "No car on this Tesla account.")
        if self.problem and self.state is None:  # nothing known yet: no "last known values" to speak of
            return self.t("unreachable_no_data", "Can't reach Tesla. Trying again soon.")
        if self.problem:
            return self.t("unreachable", "Can't reach Tesla – showing the last known values")
        return None

    def horizon(self) -> timedelta:
        """How far ahead a planned time may lie: a day more than the longest wait the budget can ask for."""
        return timedelta(days=1, seconds=self.budget.spacing(SUSPEND))

    def drop_impossible_times(self, now: datetime) -> None:
        """A Pi can boot with a wrong clock that NTP corrects later: times left far ahead would never come."""
        horizon = self.horizon()
        if too_far(self.next_poll_at, now, horizon):
            self.next_poll_at = None
        if too_far(self.source.busy_until, now, timedelta(seconds=MAX_WAIT)):
            self.source.busy_until = None
        self.schedule = self.schedule.sane(now, horizon)

    async def poll_if_due(self) -> None:
        """Runs the poll algorithm (fleet/poller.py) once next_poll_at has passed; between polls the card is
        redrawn from the last state."""
        now = self.clock()
        self.drop_impossible_times(now)
        if self.next_poll_at and now < self.next_poll_at:
            return
        plan = await self.poll()
        self.schedule = replace(self.schedule, next_read_at=plan.next_read_at)
        self.next_poll_at = plan.next_poll_at
        if self.source.busy_until and self.source.busy_until > self.next_poll_at:
            self.next_poll_at = self.source.busy_until
        self.store.save(self.state, self.next_poll_at, self.schedule, self.vehicle_key, self.vehicle_wanted)

    async def poll(self) -> Plan:
        """List the cars (free), then read the picked one only when the poller says so. The mirror's fetch_json
        waits while the screen is off, so every plan is made from the clock when an answer arrived, never from
        the moment the question was asked."""
        vehicle = await self.pick_listed_vehicle()
        now = self.clock()
        if vehicle is None:
            return plan_retry(now, self.schedule.next_read_at)
        self.follow_vehicle(vehicle)
        if vehicle.get("state") == "online":
            due = read_due_at(now, self.schedule, self.budget.spacing)
            if now < due:
                return plan_without_read(now, self.schedule.next_read_at, due)
        return await self.read_vehicle(vehicle)

    def follow_vehicle(self, vehicle: dict) -> None:
        """Another car than the one the saved values belong to (the Car setting changed, or the list's order
        with it empty): its values and schedule are not this car's, so start afresh and read it at once."""
        key = vehicle.get("vin") or str(vehicle.get("id"))
        if self.vehicle_key is not None and self.vehicle_key != key:
            self.state, self.schedule, self.next_poll_at = None, Schedule(), None
        self.vehicle_key = key

    async def pick_listed_vehicle(self) -> dict | None:
        """The wanted car from the list, or None with self.problem saying why."""
        vehicles = await self.source.list_vehicles()
        if vehicles is None:
            self.problem = self.source.problem or "unavailable"
            return None
        vehicle = pick_vehicle(vehicles, self.vehicle_wanted)
        if vehicle is None:
            self.problem = "vehicle_missing" if self.vehicle_wanted.strip() else "no_vehicle"
        elif self.schedule.failures > 0:  # the free list works, the reads still fail: the note stays
            self.problem = self.problem if self.problem not in (None, "vehicle_missing", "no_vehicle") else "unavailable"
        else:
            self.problem = None
        return vehicle

    async def read_vehicle(self, vehicle: dict) -> Plan:
        """vehicle_data when the car is online (the source makes no call for a sleeping one)."""
        new = await self.source.read(vehicle, self.state)
        now = self.clock()  # the read may have waited too
        self.problem = self.source.problem
        if new is not None:  # a failed first read leaves no state: nothing is shown or saved as "last known"
            self.state = merge_asleep(new, self.state)
        self.schedule, plan = after_read(
            now, self.schedule, listed_asleep=vehicle.get("state") != "online", attempted=self.source.attempted,
            failed=self.source.failed, problem=self.problem, activity=new.activity if new else Activity.UNKNOWN,
            spacing=self.budget.spacing, busy_until=self.source.busy_until)
        return plan

    async def render_hass(self) -> str:
        url, token, prefix = ((self.hass_url or "http://homeassistant.local:8123", "preview", PREVIEW_PREFIX)
                              if self.preview else (self.hass_url, self.hass_token, self.hass_prefix))
        if not (url and token):
            return self.message(self.t("setup_hass", "Set up Tesla in the module's settings: Home Assistant "
                                       "address and token."), "settings")
        state, problem = await fetch_state(self.fetch_json, url, token, prefix, self.state, self.clock)
        note = None
        if problem:
            note = self.hass_note(problem, prefix)
        else:
            self.state = merge_asleep(state, self.state)
            if self.preview:
                self.state = self.previewed_full_time(self.state)
            self.store.save(self.state, None, self.schedule, self.vehicle_key, self.vehicle_wanted)
        if self.state is None:
            return self.message(note, "cloud-off")
        return self.data_card(note)

    def previewed_full_time(self, state):
        """The sample's "full at" is a fixed moment that a real clock soon passes: the preview's charging car
        gets one ahead of now instead."""
        now = self.clock()
        if state.activity != Activity.CHARGING or (state.full_at is not None and state.full_at > now):
            return state
        full_at = (now + PREVIEW_FULL_IN).replace(second=0, microsecond=0)
        return replace(state, full_at=full_at, minutes_to_full=max(ceil((full_at - now).total_seconds() / 60), 0))

    def hass_note(self, problem, prefix: str) -> str:
        if problem.key == "rejected":
            return self.t("hass_rejected", "Home Assistant rejected the token. Check it in the module's settings.")
        if problem.key == "offline":
            return self.t("hass_offline", "Can't reach Home Assistant.")
        if problem.key == "car_unavailable" and self.state is None:
            return self.t("hass_car_unavailable_no_data", "Home Assistant can't reach the car.")
        if problem.key == "car_unavailable":
            return self.t("hass_car_unavailable", "Home Assistant can't reach the car – showing the last known values")
        if problem.key == "no_entities" and not prefix:
            return self.t("hass_no_car", "No Tesla found in Home Assistant.")
        if problem.key == "several_cars":
            return self.t("hass_several", "Several cars in Home Assistant: set the entity prefix to one of {list}.",
                          list=", ".join(problem.candidates[:5]))
        if problem.key == "no_entities":
            text = self.t("hass_no_entities", "No Tesla found with the prefix “{prefix}”.", prefix=prefix)
            if problem.candidates:
                text += " " + self.t("hass_candidates", "Did you mean: {list}?", list=", ".join(problem.candidates[:5]))
            return text
        return self.t("hass_error", "Couldn't read Home Assistant.")

    # ── Cards ── the context comes from CardBuilder, the template from the mirror
    def progress(self, step: int | None, warning: bool = False) -> dict | None:
        """The setup bar of a Fleet card, only while no reading exists yet (never in the preview)."""
        if step is None or self.preview or self.state is not None:
            return None
        return self.card.progress(step, warning)

    def message(self, text: str, icon: str, step: int | None = None) -> str:
        return self.render_template("widget.html", kind="message", message=self.card.message(text, icon),
                                    progress=self.progress(step, icon == "triangle-alert"))

    def login_card(self, step: int | None = None) -> str:
        url = self.login_address()
        return self.render_template("widget.html", kind="login", login=self.card.login(url, qr_svg(url)),
                                    progress=self.progress(step))

    def data_card(self, note: str | None = None) -> str:
        return self.render_template("widget.html", kind="data", card=self.card.data(self.state, note),
                                    animate=self.animate)
