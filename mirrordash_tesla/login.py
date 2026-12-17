"""Helpers for the Tesla login: the mirror's address, the QR code for the phone, the callback's little page."""

import html
import ipaddress
import socket

import segno
from fastapi.responses import (
    HTMLResponse,  # fastapi is on the mirror already: not in pyproject's dependencies
)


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


def from_home_network(host: str | None) -> bool:
    """Is this caller on the home network? The core forwards a module's routes without any login, so the module
    checks: a private, loopback or link-local address is home, anything else (public, unparsable, None) is not.
    Python counts 100.64.0.0/10 (carrier-grade NAT, Tailscale) as not private: that stays refused, which is fine."""
    try:
        address = ipaddress.ip_address(host or "")
    except ValueError:
        return False
    return address.is_private or address.is_loopback or address.is_link_local


def page(text: str, status: int = 200) -> HTMLResponse:
    """The little page the login callback shows in the phone's browser: no scripts, no assets."""
    body = (f'<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>Tesla</title><body style="font-family:sans-serif;max-width:30em;margin:3em auto;padding:0 1em">'
            f'<h1>Tesla</h1><p>{html.escape(text)}</p></body>')
    return HTMLResponse(body, status_code=status)
