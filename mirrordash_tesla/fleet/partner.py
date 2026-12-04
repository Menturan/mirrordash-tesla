"""One-time partner registration: Tesla only talks to a region's Fleet API for an app that registered its
domain there (the domain serves the public key under /.well-known/appspecific/). Done once per domain, region
and app (client_id).

A failed try is saved (partner.json: failures, retry_at, problem, failed_for) so a restart does not try again
at once, and Tesla bills every answer: the wait is 10 minutes, doubled after each failure, at most 24 hours.
A failure belongs to the domain, region and client_id it happened with; with other values it no longer counts
(a fixed typo is tried at once)."""

import os
from dataclasses import asdict, dataclass
from datetime import timedelta

from .. import jsonfile
from .auth import now_utc
from .schedule import parse_time, too_far

RETRY_WAIT = 600  # seconds after the first failure; doubled for every one in a row
RETRY_WAIT_MAX = 24 * 3600


def key_url(domain: str) -> str:
    return f"https://{domain}/.well-known/appspecific/com.tesla.3p.public-key.pem"


@dataclass(frozen=True)
class PartnerProblem:
    key: str  # "no_token" (no client_credentials token) or "refused" (Tesla refused partner_accounts)
    detail: str  # the auth problem ("login_needed"/"unavailable") or the fetch error ("http 412", "offline", ...)
    url: str  # key_url(domain): the public key address the owner should check


class PartnerRegistration:
    def __init__(self, data_dir: str, auth, fetch_json, clock=now_utc):
        self.file = os.path.join(data_dir, "partner.json")
        self.auth, self.fetch_json, self.clock = auth, fetch_json, clock
        self._domain: str | None = None  # the domain last asked about: what retry_at()/problem() judge by
        self._memory: dict = {}  # what was last written: the same answers when the file can't be written

    def _saved(self) -> dict:
        return self._memory or jsonfile.load(self.file)

    def _write(self, data: dict) -> None:
        self._memory = data
        jsonfile.save(self.file, data)  # on failure the memory still holds it until a restart

    def registered(self, domain: str) -> bool:
        self._domain = domain
        saved = self._saved()
        return (saved.get("domain") == domain and saved.get("audience") == self.auth.audience
                and saved.get("client_id") == self.auth.client_id)

    def _failure(self, domain: str | None) -> dict:
        """The saved file when its failure was for the current domain, region and client_id, else {}."""
        saved = self._saved()
        domain = domain or self._domain
        for_ = saved.get("failed_for")
        if not isinstance(for_, dict) or for_.get("audience") != self.auth.audience \
                or for_.get("client_id") != self.auth.client_id or (domain and for_.get("domain") != domain):
            return {}
        return saved

    def retry_at(self, domain: str | None = None):
        """When a failed registration may be tried again (None: any time). A time more than a day ahead is a
        wrong clock's leftover and counts as due."""
        when = parse_time(self._failure(domain).get("retry_at"))
        return None if too_far(when, self.clock()) else when

    def problem(self, domain: str | None = None) -> PartnerProblem | None:
        """The problem of the last failed try (also from before a restart)."""
        stored = self._failure(domain).get("problem")
        try:
            return PartnerProblem(stored["key"], stored["detail"], stored["url"])
        except (KeyError, TypeError):
            return None

    def _failed(self, domain: str, problem: PartnerProblem) -> PartnerProblem:
        saved = self._saved()
        failures = self._failure(domain).get("failures", 0)
        failures = failures if isinstance(failures, int) else 0
        wait = min(RETRY_WAIT * 2 ** min(failures, 12), RETRY_WAIT_MAX)
        self._write({
            **saved, "failures": failures + 1, "problem": asdict(problem),
            "retry_at": (self.clock() + timedelta(seconds=wait)).isoformat(),
            "failed_for": {"domain": domain, "audience": self.auth.audience, "client_id": self.auth.client_id}})
        return problem

    async def ensure(self, domain: str) -> PartnerProblem | None:
        """None when registered (now or earlier), else the problem for the settings page to word."""
        if self.registered(domain):
            return None
        url = key_url(domain)
        token, problem = await self.auth.partner_token()
        if not token:
            return self._failed(domain, PartnerProblem("no_token", problem or "", url))
        _, error = await self.fetch_json(
            f"{self.auth.audience}/api/1/partner_accounts", method="POST", max_age=0,
            headers={"Authorization": f"Bearer {token}"}, json={"domain": domain})
        if error:  # fetch_json doesn't hand over an error's body: only its status is known
            return self._failed(domain, PartnerProblem("refused", error, url))
        self._write({"domain": domain, "audience": self.auth.audience,
                                  "client_id": self.auth.client_id, "registered_at": self.clock().isoformat()})
        return None
