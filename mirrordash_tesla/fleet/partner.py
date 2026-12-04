"""One-time partner registration: Tesla only talks to a region's Fleet API for an app that registered its
domain there (the domain serves the public key under /.well-known/appspecific/). Done once per domain+region."""

import json
import os

from .auth import now_utc


def key_url(domain: str) -> str:
    return f"https://{domain}/.well-known/appspecific/com.tesla.3p.public-key.pem"


class PartnerRegistration:
    def __init__(self, data_dir: str, auth, fetch_json, clock=now_utc):
        self.file = os.path.join(data_dir, "partner.json")
        self.auth, self.fetch_json, self.clock = auth, fetch_json, clock

    def registered(self, domain: str) -> bool:
        try:
            with open(self.file, encoding="utf-8") as f:
                saved = json.load(f)
        except (OSError, ValueError):
            return False
        return saved.get("domain") == domain and saved.get("audience") == self.auth.audience

    async def ensure(self, domain: str) -> str | None:
        """None when registered (now or earlier), else a readable problem for the settings page."""
        if self.registered(domain):
            return None
        token, problem = await self.auth.partner_token()
        if not token:
            return f"Could not get a partner token from Tesla ({problem}). Check the client ID and secret."
        answer, error = await self.fetch_json(
            f"{self.auth.audience}/api/1/partner_accounts", method="POST", max_age=0,
            headers={"Authorization": f"Bearer {token}"}, json={"domain": domain})
        if error:
            # fetch_json doesn't hand over an error's body, so Tesla's own message is lost: name the usual cause
            return (f"Tesla refused the registration ({error}). Is your public key reachable at "
                    f"{key_url(domain)} ?")
        tmp = self.file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"domain": domain, "audience": self.auth.audience,
                       "registered_at": self.clock().isoformat()}, f)
        os.replace(tmp, self.file)
        return None
