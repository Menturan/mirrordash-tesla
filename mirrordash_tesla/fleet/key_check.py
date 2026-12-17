"""Is the public key there, before the owner logs in? Tesla only accepts the app once its domain serves the key
(see partner.py); without this check a missing or wrong file is only noticed after the login."""

from .partner import key_url

PEM_LINE = "-----BEGIN PUBLIC KEY-----"


async def check_key(fetch, domain: str) -> str | None:
    """None when the domain serves a public key, else why not: "unreachable" (offline, a server error: may pass
    by itself), "missing" (404 and the like) or "not_a_key" (the file is there, the template's placeholder text).
    `fetch` is the mirror's raw fetch: it answers (bytes, error)."""
    data, error = await fetch(key_url(domain), max_age=0, cache=False, timeout=10)
    if error:
        return "unreachable" if error == "offline" or error.startswith("http 5") else "missing"
    return None if PEM_LINE in (data or b"").decode("utf-8", errors="replace") else "not_a_key"
