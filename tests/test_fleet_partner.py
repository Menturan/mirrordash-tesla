import json

import pytest

from mirrordash_tesla.fleet.auth import AUDIENCE_NA, TeslaAuth
from mirrordash_tesla.fleet.partner import PartnerRegistration
from tests.fleet_helpers import Answer, Clock, fetch

PARTNER_TOKEN = Answer({"access_token": "ptok"})
OK = Answer({"response": {"domain": "mirror.example.org"}})


def make(tmp_path, *answers, audience="https://fleet-api.prd.eu.vn.cloud.tesla.com"):
    f = fetch(*answers)
    auth = TeslaAuth(str(tmp_path), "cid", "sec", "https://x/cb", f, audience=audience, clock=Clock())
    return PartnerRegistration(str(tmp_path), auth, f, Clock()), f


@pytest.mark.asyncio
async def test_registers_once_and_remembers(tmp_path):
    p, f = make(tmp_path, PARTNER_TOKEN, OK)
    assert await p.ensure("mirror.example.org") is None
    call = f.call_args
    assert call.args[0].endswith("/api/1/partner_accounts") and call.kwargs["method"] == "POST"
    assert call.kwargs["json"] == {"domain": "mirror.example.org"}
    assert call.kwargs["headers"] == {"Authorization": "Bearer ptok"}
    saved = json.loads((tmp_path / "partner.json").read_text())
    assert saved["domain"] == "mirror.example.org" and saved["registered_at"].startswith("2026-06-10T10:30")
    assert await p.ensure("mirror.example.org") is None and f.await_count == 2  # nothing more sent


@pytest.mark.asyncio
async def test_redone_when_domain_or_region_changes(tmp_path):
    p, f = make(tmp_path, PARTNER_TOKEN, OK, PARTNER_TOKEN, OK)
    await p.ensure("a.example.org")
    await p.ensure("b.example.org")
    assert f.await_count == 4
    p2, f2 = make(tmp_path, PARTNER_TOKEN, OK, audience=AUDIENCE_NA)
    await p2.ensure("b.example.org")
    assert f2.await_count == 2


@pytest.mark.asyncio
async def test_error_is_readable_and_not_remembered(tmp_path):
    p, _ = make(tmp_path, PARTNER_TOKEN, Answer(None, "http 424"))
    message = await p.ensure("mirror.example.org")
    assert "http 424" in message and "https://mirror.example.org/.well-known/appspecific/com.tesla.3p.public-key.pem" in message
    assert not (tmp_path / "partner.json").exists()


@pytest.mark.asyncio
async def test_partner_token_failure_reported(tmp_path):
    p, f = make(tmp_path, Answer(None, "http 400"))
    assert "partner token" in await p.ensure("mirror.example.org")
    assert f.await_count == 1


def test_a_broken_partner_file_counts_as_not_registered(tmp_path):
    (tmp_path / "partner.json").write_text("{broken")
    p, _ = make(tmp_path)
    assert p.registered("mirror.example.org") is False
