"""One-time partner registration: Tesla only talks to a region's Fleet API for an app that registered its
domain there (the domain serves the public key under /.well-known/appspecific/). Done once per domain+region.

A failed try is saved (partner.json: failures, retry_at, problem) so a restart does not try again at once, and
Tesla bills every answer: the wait is 10 minutes, doubled after each failure, at most 24 hours."""

import os
from datetime import timedelta

from .. import jsonfile
from .auth import now_utc
from .schedule import parse_time, too_far

RETRY_WAIT = 600  # seconds after the first failure; doubled for every one in a row
RETRY_WAIT_MAX = 24 * 3600


def key_url(domain: str) -> str:
    return f"https://{domain}/.well-known/appspecific/com.tesla.3p.public-key.pem"


class PartnerRegistration:
    def __init__(self, data_dir: str, auth, fetch_json, clock=now_utc):
        self.file = os.path.join(data_dir, "partner.json")
        self.auth, self.fetch_json, self.clock = auth, fetch_json, clock

    def registered(self, domain: str) -> bool:
        saved = jsonfile.load(self.file)
        return saved.get("domain") == domain and saved.get("audience") == self.auth.audience

    def retry_at(self):
        """When a failed registration may be tried again (None: any time). A time more than a day ahead is a
        wrong clock's leftover and counts as due."""
        when = parse_time(jsonfile.load(self.file).get("retry_at"))
        return None if too_far(when, self.clock()) else when

    def problem(self) -> str | None:
        """The problem of the last failed try (also from before a restart)."""
        return jsonfile.load(self.file).get("problem")

    def _failed(self, problem: str) -> str:
        saved = jsonfile.load(self.file)
        failures = saved.get("failures", 0) if isinstance(saved.get("failures"), int) else 0
        wait = min(RETRY_WAIT * 2 ** min(failures, 12), RETRY_WAIT_MAX)
        jsonfile.save(self.file, {**saved, "failures": failures + 1, "problem": problem,
                                  "retry_at": (self.clock() + timedelta(seconds=wait)).isoformat()})
        return problem

    async def ensure(self, domain: str) -> str | None:
        """None when registered (now or earlier), else a readable problem for the settings page."""
        if self.registered(domain):
            return None
        token, problem = await self.auth.partner_token()
        if not token:
            return self._failed(f"Could not get a partner token from Tesla ({problem}). Check the client ID and "
                                "secret.")
        _, error = await self.fetch_json(
            f"{self.auth.audience}/api/1/partner_accounts", method="POST", max_age=0,
            headers={"Authorization": f"Bearer {token}"}, json={"domain": domain})
        if error:
            # fetch_json doesn't hand over an error's body, so Tesla's own message is lost: name the usual cause
            return self._failed(f"Tesla refused the registration ({error}). Is your public key reachable at "
                                f"{key_url(domain)} ?")
        jsonfile.save(self.file, {"domain": domain, "audience": self.auth.audience,
                                  "registered_at": self.clock().isoformat()})
        return None
