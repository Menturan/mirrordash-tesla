"""OAuth for Tesla's Fleet API. Every owner registers their own Tesla app, so client_id and client_secret
are settings, never shipped with the module.

The mirror's fetch_json gives (data, error) and never the body of a failed call, so a refusal is told apart
only by its status: "rejected" is 401/403, "http 400" is Tesla's 400, "offline" no answer.

All clocks are callables returning an aware UTC datetime, so tests can fake time.
"""

import asyncio
import base64
import hmac
import json
import logging
import os
import secrets
import urllib.parse
from datetime import UTC, datetime, timedelta

from .. import jsonfile
from .schedule import parse_time

logger = logging.getLogger("mirrordash.modules.mirrordash_tesla")

AUTHORIZE_URL = "https://auth.tesla.com/oauth2/v3/authorize"
TOKEN_URL = "https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token"
AUDIENCE_EU = "https://fleet-api.prd.eu.vn.cloud.tesla.com"
AUDIENCE_NA = "https://fleet-api.prd.na.vn.cloud.tesla.com"
SCOPE = "openid offline_access vehicle_device_data"

LOGIN_NEEDED = "login_needed"  # the owner has to log in to Tesla again
UNAVAILABLE = "unavailable"  # Tesla can't be reached or had a hiccup: keep the login, try again later
NONCE_LIFETIME = timedelta(minutes=15)  # a login started longer ago than this is not accepted any more
NONCE_MAX = 5  # logins in progress at once
PASTED_RETRY_SECONDS = 600  # a pasted code that Tesla never saw is sent again this often, not at every render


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
        # refresh_token, audience (of the login), nonces (logins in progress: n, at), pasted_code, pasted_retry_at
        self.state = self._load()
        self._lock = asyncio.Lock()  # one code exchange or refresh at a time: refresh tokens are single-use
        self._access: tuple[str, datetime] | None = None  # kept in memory only: it's cheap to get a new one

    # ── persistence ── data_dir is kept and backed up
    def _load(self) -> dict:
        return jsonfile.load(self.state_file)

    def _save(self) -> None:
        """Whole or not at all, and readable by the mirror's user only: it holds a long-lived secret."""
        if not jsonfile.save(self.state_file, self.state):
            # refresh tokens are single-use: if this one is lost, a restart needs a new login
            logger.warning("Could not save the Tesla login to %s", self.state_file)

    @property
    def logged_in(self) -> bool:
        return bool(self.state.get("refresh_token")) and self._audience_matches()

    def _audience_matches(self) -> bool:
        """A login made for the other region is no use here; a file without audience (old) counts as matching."""
        stored = self.state.get("audience")
        return stored is None or stored == self.audience

    # ── logging in ──
    def start_login(self, callback_url: str) -> str:
        """The Tesla login address. The nonce is saved first: a restart between login and callback is fine.
        Several logins may be under way (two phones); each nonce works once, for 15 minutes."""
        state = make_state(callback_url)
        nonces = self._live_nonces() + [{"n": parse_state(state)[1], "at": self.clock().isoformat()}]
        self.state["nonces"] = nonces[-NONCE_MAX:]
        self._save()
        return login_url(self.client_id, self.redirect_uri, state)

    def _live_nonces(self) -> list[dict]:
        now = self.clock()
        found = self.state.get("nonces")
        entries = [e for e in found if isinstance(e, dict) and isinstance(e.get("n"), str)] \
            if isinstance(found, list) else []
        return [e for e in entries if (at := parse_time(e.get("at"))) and now - at < NONCE_LIFETIME]

    def _match_nonce(self, state: str | None) -> str | None:
        """The nonce of a login we started that this state carries (None: not ours, used up or too old)."""
        parsed = parse_state(state) if state else None
        if not parsed:
            return None
        candidates = [e["n"] for e in self._live_nonces()]
        if isinstance(self.state.get("nonce"), str):  # old files: one nonce, accepted once
            candidates.append(self.state["nonce"])
        return next((n for n in candidates if hmac.compare_digest(parsed[1].encode(), n.encode())), None)

    def _use_nonce(self, nonce: str | None) -> None:
        if nonce is None:
            return
        self.state["nonces"] = [e for e in self._live_nonces() if e["n"] != nonce]
        if self.state.get("nonce") == nonce:
            self.state.pop("nonce")

    def check_state(self, state: str | None) -> bool:
        """Does this state carry the nonce of a login we started? A used nonce is gone, so it works once."""
        return self._match_nonce(state) is not None

    async def handle_callback(self, code: str, state: str | None) -> str | None:
        """The callback's code and state. None when logged in, else the problem."""
        nonce = self._match_nonce(state)
        if nonce is None:
            return LOGIN_NEEDED
        return await self._exchange(code, nonce)

    async def use_pasted(self, pasted: str) -> str | None:
        """Fallback when the callback can't reach the mirror: the owner pastes the address or the code. A code
        works once, so the same pasted text (kept in the settings) isn't sent again; one Tesla never saw
        (unreachable) is sent again every 10 minutes. A failed pasted code never removes an existing login."""
        code, state = parse_pasted(pasted)
        if not code or not self._pasted_is_due(code):
            return None if self.logged_in else LOGIN_NEEDED
        nonce = self._match_nonce(state) if state is not None else None
        if state is not None and nonce is None:
            return LOGIN_NEEDED
        self.state["pasted_code"] = code
        problem = await self._exchange(code, nonce)
        if problem == UNAVAILABLE:
            self.state["pasted_retry_at"] = (self.clock() + timedelta(seconds=PASTED_RETRY_SECONDS)).isoformat()
        else:
            self.state.pop("pasted_retry_at", None)
        self._save()
        return problem

    def _pasted_is_due(self, code: str) -> bool:
        """A new code, or the last one when Tesla never saw it and the retry time has come."""
        if code not in (self.state.get("pasted_code"), self.state.get("last_code")):  # last_code: old files
            return True
        retry_at = parse_time(self.state.get("pasted_retry_at"))
        return retry_at is not None and self.clock() >= retry_at

    async def _exchange(self, code: str, nonce: str | None = None) -> str | None:
        """Swap a login code for tokens. A code Tesla rejects never removes an existing login."""
        async with self._lock:
            answer, error = await self._token_call({
                "grant_type": "authorization_code", "client_id": self.client_id,
                "client_secret": self.client_secret, "code": code, "audience": self.audience,
                "redirect_uri": self.redirect_uri})
            problem = self._take(answer, error, drop_login_on_failure=False)
            if problem != UNAVAILABLE:  # Tesla saw the code: the login nonce is used up
                self._use_nonce(nonce)
                self._save()
            return problem

    # ── tokens ──
    async def _token_call(self, form: dict):
        """A POST to Tesla's token endpoint. cache=False: the answer holds tokens, so the mirror must not keep it
        in its fetch cache (a plain file per refresh), and a failure must not hand back an old token answer."""
        return await self.fetch_json(TOKEN_URL, method="POST", max_age=0, cache=False, data=form)

    def _take(self, answer, error, drop_login_on_failure: bool) -> str | None:
        """Keep what a token answer gave. The new refresh token is saved BEFORE the access token is usable:
        refresh tokens are single-use, so losing it on a crash would force a new login. Only a failed refresh
        (drop_login_on_failure) means the login is gone; a failed code exchange leaves an existing one alone."""
        if error in ("offline", "invalid") or (error or "").startswith(("http 5", "http 429")):
            self._save()
            return UNAVAILABLE
        if error or not (answer or {}).get("access_token"):  # 400/401: code old, login revoked or expired
            if drop_login_on_failure:
                self.state.pop("refresh_token", None)
                self._access = None
            self._save()
            return LOGIN_NEEDED
        self.state["refresh_token"] = answer.get("refresh_token") or self.state.get("refresh_token")
        if not drop_login_on_failure:  # a code exchange: this login is for the configured region
            self.state["audience"] = self.audience
        else:  # a refresh of an older file: record the region the login works for
            self.state.setdefault("audience", self.audience)
        self._save()
        self._access = (answer["access_token"], self.clock() + timedelta(seconds=answer.get("expires_in", 300) - 60))
        return None

    def _cached_access(self) -> str | None:
        return self._access[0] if self._access and self.clock() < self._access[1] else None

    async def access_token(self) -> tuple[str | None, str | None]:
        """(token, problem): a valid access token, refreshing when the cached one is about to run out."""
        if not self.logged_in:
            return None, LOGIN_NEEDED
        if cached := self._cached_access():
            return cached, None
        async with self._lock:
            if cached := self._cached_access():  # a concurrent call refreshed while we waited
                return cached, None
            if not self.logged_in:
                return None, LOGIN_NEEDED
            answer, error = await self._token_call({
                "grant_type": "refresh_token", "client_id": self.client_id,
                "refresh_token": self.state["refresh_token"]})
            problem = self._take(answer, error, drop_login_on_failure=True)
            return (self._access[0], None) if problem is None else (None, problem)

    def forget_access_token(self) -> None:
        """The API said 401: the cached token was cut short; the next call refreshes."""
        self._access = None

    async def partner_token(self) -> tuple[str | None, str | None]:
        """(token, problem) for registering the app (client_credentials); used once, so not cached."""
        answer, error = await self._token_call({
            "grant_type": "client_credentials", "client_id": self.client_id, "client_secret": self.client_secret,
            "scope": SCOPE, "audience": self.audience})
        if error or not (answer or {}).get("access_token"):
            return None, UNAVAILABLE if error in ("offline", "invalid") or (error or "").startswith(("http 5", "http 429")) else LOGIN_NEEDED
        return answer["access_token"], None
