import json

import pytest

from mirrordash_tesla.fleet.auth import AUDIENCE_NA, TeslaAuth
from mirrordash_tesla.fleet.partner import PartnerProblem, PartnerRegistration, key_url
from tests.fleet_helpers import Answer, Clock, fetch

PARTNER_TOKEN = Answer({"access_token": "ptok"})
OK = Answer({"response": {"domain": "mirror.example.org"}})


def make(tmp_path, *answers, audience="https://fleet-api.prd.eu.vn.cloud.tesla.com", client_id="cid"):
    f = fetch(*answers)
    auth = TeslaAuth(str(tmp_path), client_id, "sec", "https://x/cb", f, audience=audience, clock=Clock())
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
async def test_a_refusal_is_a_structured_problem_and_not_remembered_as_a_registration(tmp_path):
    p, _ = make(tmp_path, PARTNER_TOKEN, Answer(None, "http 424"))
    problem = await p.ensure("mirror.example.org")
    assert problem == PartnerProblem("refused", "http 424", key_url("mirror.example.org"))
    assert key_url("mirror.example.org") == "https://mirror.example.org/.well-known/appspecific/com.tesla.3p.public-key.pem"
    assert not p.registered("mirror.example.org") and p.problem() == problem


@pytest.mark.asyncio
async def test_partner_token_failure_reported(tmp_path):
    p, f = make(tmp_path, Answer(None, "http 400"))
    assert await p.ensure("mirror.example.org") == PartnerProblem(
        "no_token", "login_needed", key_url("mirror.example.org"))
    assert f.await_count == 1


@pytest.mark.asyncio
async def test_partner_token_outage_is_unavailable(tmp_path):
    p, _ = make(tmp_path, Answer(None, "offline"))
    assert (await p.ensure("mirror.example.org")).detail == "unavailable"


@pytest.mark.asyncio
async def test_a_new_client_id_registers_again(tmp_path):
    p, _ = make(tmp_path, PARTNER_TOKEN, OK)
    await p.ensure("mirror.example.org")
    assert json.loads((tmp_path / "partner.json").read_text())["client_id"] == "cid"
    p2, f2 = make(tmp_path, PARTNER_TOKEN, OK, client_id="newid")
    assert not p2.registered("mirror.example.org")
    assert await p2.ensure("mirror.example.org") is None and f2.await_count == 2


def test_an_old_file_without_client_id_registers_again(tmp_path):
    (tmp_path / "partner.json").write_text(json.dumps({"domain": "d.org", "audience": A_EU}))
    p, _ = make(tmp_path)
    assert not p.registered("d.org")


A_EU = "https://fleet-api.prd.eu.vn.cloud.tesla.com"


@pytest.mark.asyncio
async def test_a_stored_failure_belongs_to_domain_region_and_client(tmp_path):
    p, _ = make(tmp_path, Answer(None, "http 400"))
    await p.ensure("typo.example.org")
    assert p.retry_at() is not None and p.problem() is not None
    assert p.retry_at("typo.example.org") is not None
    assert p.retry_at("fixed.example.org") is None and p.problem("fixed.example.org") is None
    other_client, _ = make(tmp_path, client_id="other")
    assert other_client.retry_at("typo.example.org") is None and other_client.problem("typo.example.org") is None
    other_region, _ = make(tmp_path, audience=AUDIENCE_NA)
    assert other_region.retry_at("typo.example.org") is None


@pytest.mark.asyncio
async def test_the_domain_last_asked_about_is_used_when_none_is_given(tmp_path):
    p, _ = make(tmp_path, Answer(None, "http 400"))
    await p.ensure("typo.example.org")
    p.registered("fixed.example.org")
    assert p.retry_at() is None and p.problem() is None


@pytest.mark.asyncio
async def test_failures_for_another_identity_start_the_count_again(tmp_path):
    p, _ = make(tmp_path, Answer(None, "http 400"), Answer(None, "http 400"), Answer(None, "http 400"))
    await p.ensure("a.example.org")
    await p.ensure("a.example.org")
    await p.ensure("b.example.org")
    assert json.loads((tmp_path / "partner.json").read_text())["failures"] == 1


def test_a_broken_partner_file_counts_as_not_registered(tmp_path):
    (tmp_path / "partner.json").write_text("{broken")
    p, _ = make(tmp_path)
    assert p.registered("mirror.example.org") is False


@pytest.mark.asyncio
async def test_failures_double_the_wait_from_10_minutes_to_24_hours_and_a_success_resets(tmp_path):
    clock = Clock()
    p, _ = make(tmp_path, *[Answer(None, "http 400")] * 12, PARTNER_TOKEN, OK)
    p.clock = clock
    assert p.retry_at() is None
    waits = []
    for _ in range(12):
        await p.ensure("mirror.example.org")
        waits.append((p.retry_at() - clock()).total_seconds())
    assert waits[:5] == [600, 1200, 2400, 4800, 9600] and waits[-1] == 86400
    assert json.loads((tmp_path / "partner.json").read_text())["failures"] == 12
    assert await p.ensure("mirror.example.org") is None  # tried again (a forced login does)
    assert p.registered("mirror.example.org") and p.retry_at() is None and p.problem() is None


@pytest.mark.asyncio
async def test_the_retry_time_survives_a_restart(tmp_path):
    p, _ = make(tmp_path, Answer(None, "http 400"))
    await p.ensure("mirror.example.org")
    again, _ = make(tmp_path)
    assert again.retry_at() == p.retry_at() and again.problem() == p.problem()


@pytest.mark.asyncio
async def test_a_retry_time_more_than_a_day_ahead_is_a_wrong_clocks_leftover(tmp_path):
    p, _ = make(tmp_path, Answer(None, "http 400"))
    await p.ensure("mirror.example.org")
    p.clock.advance(-3 * 86400)  # make() gives the registration its own clock: the time is far ahead now
    assert p.retry_at() is None
