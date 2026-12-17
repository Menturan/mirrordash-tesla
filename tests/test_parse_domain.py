import pytest

from mirrordash_tesla.fleet.key_check import check_key
from mirrordash_tesla.login import from_home_network
from mirrordash_tesla.parse import parse_domain

from .fleet_helpers import Answer, fetch


@pytest.mark.parametrize("typed, domain", [
    ("name.github.io", "name.github.io"),
    ("https://name.github.io/", "name.github.io"),
    ("http://name.github.io", "name.github.io"),
    ("name.github.io/callback", "name.github.io"),
    ("Name.GitHub.io", "name.github.io"),
    ("name.github.io:8443/x", "name.github.io"),
    ("  name.github.io  ", "name.github.io"),
    ("", ""), ("  ", ""), (None, ""), ("https://", ""),
])
def test_parse_domain(typed, domain):
    assert parse_domain(typed) == domain


@pytest.mark.parametrize("host, home", [
    ("192.168.1.20", True), ("10.1.2.3", True), ("127.0.0.1", True), ("::1", True), ("169.254.0.5", True),
    ("8.8.8.8", False), ("100.64.0.1", False), (None, False), ("", False), ("testclient", False),
])
def test_from_home_network(host, home):
    assert from_home_network(host) is home


@pytest.mark.asyncio
@pytest.mark.parametrize("answer, result", [
    (Answer(b"-----BEGIN PUBLIC KEY-----\nabc\n"), None),
    (Answer(b"\xff-----BEGIN PUBLIC KEY-----"), None),
    (Answer(b"placeholder"), "not_a_key"),
    (Answer(None, "offline"), "unreachable"),
    (Answer(None, "http 502"), "unreachable"),
    (Answer(None, "http 404"), "missing"),
    (Answer(None, "rejected"), "missing"),
    (Answer(None, "invalid"), "missing"),
])
async def test_check_key(answer, result):
    assert await check_key(fetch(answer), "name.github.io") == result
