"""OAuth for Tesla's Fleet API. Every owner registers their own Tesla app, so client_id and client_secret
are settings, never shipped with the module.

The mirror's fetch_json gives (data, error) and never the body of a failed call, so a refusal is told apart
only by its status: "rejected" is 401/403, "http 400" is Tesla's 400, "offline" no answer.

All clocks are callables returning an aware UTC datetime, so tests can fake time.
"""

import base64
import hmac
import json
import os
import secrets
import urllib.parse
from datetime import UTC, datetime, timedelta

AUTHORIZE_URL = "https://auth.tesla.com/oauth2/v3/authorize"
TOKEN_URL = "https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token"
AUDIENCE_EU = "https://fleet-api.prd.eu.vn.cloud.tesla.com"
AUDIENCE_NA = "https://fleet-api.prd.na.vn.cloud.tesla.com"
SCOPE = "openid offline_access vehicle_device_data"

LOGIN_NEEDED = "login_needed"  # the owner has to log in to Tesla again
UNAVAILABLE = "unavailable"  # Tesla can't be reached or had a hiccup: keep the login, try again later


def now_utc() -> datetime:
    return datetime.now(UTC)


def login_url(client_id: str, redirect_uri: str, state: str) -> str:
    return AUTHORIZE_URL + "?" + urllib.parse.urlencode({
        "response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri, "scope": SCOPE,
        "state": state, "prompt_missing_scopes": "true"})


def make_state(callback_url: str) -> str:
    """The state Tesla hands back: the mirror's own callback address (a phone logs in on tesla.com, which
    redirects to a fixed registered address; that address can send the browser on to the mirror) and a random
    nonce that proves the answer belongs to a login this module started."""
    raw = json.dumps({"cb": callback_url, "n": secrets.token_urlsafe(16)}).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def parse_state(state: str) -> tuple[str, str] | None:
    """(callback_url, nonce), or None for anything that isn't a state made by make_state."""
    try:
        data = json.loads(base64.urlsafe_b64decode(state + "=" * (-len(state) % 4)))
        callback, nonce = data["cb"], data["n"]
    except (ValueError, KeyError, TypeError):
        return None
    return (callback, nonce) if isinstance(callback, str) and isinstance(nonce, str) else None


def parse_pasted(pasted: str) -> tuple[str, str | None]:
    """(code, state) from a pasted redirect address (…?code=…&state=…) or from the bare code."""
    pasted = pasted.strip()
    if "code=" in pasted:
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(pasted).query or pasted)
        return query.get("code", [""])[0], query.get("state", [None])[0]
    return pasted, None


class TeslaAuth:
    def __init__(self, data_dir: str, client_id: str, client_secret: str, redirect_uri: str, fetch_json,
                 audience: str = AUDIENCE_EU, clock=now_utc):
        self.state_file = os.path.join(data_dir, "token.json")
        self.client_id, self.client_secret, self.redirect_uri = client_id, client_secret, redirect_uri
        self.audience, self.fetch_json, self.clock = audience, fetch_json, clock
        self.state = self._load()  # refresh_token, nonce (of the login in progress), last_code
        self._access: tuple[str, datetime] | None = None  # kept in memory only: it's cheap to get a new one

    # ── persistence ── data_dir is kept and backed up
    def _load(self) -> dict:
        try:
            with open(self.state_file, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        """Whole or not at all, and readable by the mirror's user only: it holds a long-lived secret."""
        tmp = self.state_file + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.state, f)
        os.replace(tmp, self.state_file)

    @property
    def logged_in(self) -> bool:
        return bool(self.state.get("refresh_token"))

    # ── logging in ──
    def start_login(self, callback_url: str) -> str:
        """The Tesla login address. The nonce is saved first: a restart between login and callback is fine."""
        state = make_state(callback_url)
        self.state["nonce"] = parse_state(state)[1]
        self._save()
        return login_url(self.client_id, self.redirect_uri, state)

    def check_state(self, state: str | None) -> bool:
        """Does this state carry the nonce of the login we started? A used nonce is gone, so it works once."""
        parsed = parse_state(state) if state else None
        saved = self.state.get("nonce")
        return bool(parsed and saved and hmac.compare_digest(parsed[1].encode(), saved.encode()))

    async def handle_callback(self, code: str, state: str | None) -> str | None:
        """The callback's code and state. None when logged in, else the problem."""
        if not self.check_state(state):
            return LOGIN_NEEDED
        return await self._exchange(code)

    async def use_pasted(self, pasted: str) -> str | None:
        """Fallback when the callback can't reach the mirror: the owner pastes the address or the code. A code
        works once, so the same pasted text (kept in the settings) isn't sent again."""
        code, state = parse_pasted(pasted)
        if not code or code == self.state.get("last_code"):
            return None if self.logged_in else LOGIN_NEEDED
        if state is not None and not self.check_state(state):
            return LOGIN_NEEDED
        return await self._exchange(code)

    async def _exchange(self, code: str) -> str | None:
        self.state["last_code"] = code
        self.state.pop("nonce", None)
        answer, error = await self.fetch_json(TOKEN_URL, method="POST", max_age=0, data={
            "grant_type": "authorization_code", "client_id": self.client_id, "client_secret": self.client_secret,
            "code": code, "audience": self.audience, "redirect_uri": self.redirect_uri})
        problem = self._take(answer, error)
        if problem == UNAVAILABLE:  # Tesla never saw the code: a pasted one may be tried again
            self.state.pop("last_code", None)
            self._save()
        return problem

    # ── tokens ──
    def _take(self, answer, error) -> str | None:
        """Keep what a token answer gave. The new refresh token is saved BEFORE the access token is usable:
        refresh tokens are single-use, so losing it on a crash would force a new login."""
        if error in ("offline", "invalid") or (error or "").startswith(("http 5", "http 429")):
            self._save()
            return UNAVAILABLE
        if error or not (answer or {}).get("access_token"):  # 400/401: code old, login revoked or expired
            self.state.pop("refresh_token", None)
            self._access = None
            self._save()
            return LOGIN_NEEDED
        self.state["refresh_token"] = answer.get("refresh_token") or self.state.get("refresh_token")
        self._save()
        self._access = (answer["access_token"], self.clock() + timedelta(seconds=answer.get("expires_in", 300) - 60))
        return None

    async def access_token(self) -> tuple[str | None, str | None]:
        """(token, problem): a valid access token, refreshing when the cached one is about to run out."""
        if self._access and self.clock() < self._access[1]:
            return self._access[0], None
        if not self.logged_in:
            return None, LOGIN_NEEDED
        answer, error = await self.fetch_json(TOKEN_URL, method="POST", max_age=0, data={
            "grant_type": "refresh_token", "client_id": self.client_id,
            "refresh_token": self.state["refresh_token"]})
        problem = self._take(answer, error)
        return (self._access[0], None) if problem is None else (None, problem)

    def forget_access_token(self) -> None:
        """The API said 401: the cached token was cut short; the next call refreshes."""
        self._access = None

    async def partner_token(self) -> tuple[str | None, str | None]:
        """(token, problem) for registering the app (client_credentials); used once, so not cached."""
        answer, error = await self.fetch_json(TOKEN_URL, method="POST", max_age=0, data={
            "grant_type": "client_credentials", "client_id": self.client_id, "client_secret": self.client_secret,
            "scope": SCOPE, "audience": self.audience})
        if error or not (answer or {}).get("access_token"):
            return None, UNAVAILABLE if error in ("offline", "invalid") or (error or "").startswith(("http 5", "http 429")) else LOGIN_NEEDED
        return answer["access_token"], None
