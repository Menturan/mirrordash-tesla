import json
import os
import stat
import urllib.parse

import pytest

from mirrordash_tesla.fleet import auth as A
from tests.fleet_helpers import Answer, Clock, fetch

TOKENS = {"access_token": "acc1", "refresh_token": "ref1", "expires_in": 28800}


def make(tmp_path, fetch_json, clock=None):
    return A.TeslaAuth(str(tmp_path), "cid", "sec", "https://example.org/cb", fetch_json, clock=clock or Clock())


def saved(tmp_path):
    return json.loads((tmp_path / "token.json").read_text())


def test_login_url_params():
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(A.login_url("cid", "https://x/cb", "st")).query)
    assert query["response_type"] == ["code"] and query["client_id"] == ["cid"]
    assert query["redirect_uri"] == ["https://x/cb"] and query["state"] == ["st"]
    assert query["scope"] == [A.SCOPE] and query["prompt_missing_scopes"] == ["true"]


def test_state_round_trip_and_garbage():
    callback, nonce = A.parse_state(A.make_state("http://mirror.local/cb"))
    assert callback == "http://mirror.local/cb" and len(nonce) >= 16
    for bad in ("", "!!!", "e30", A.make_state("x")[:-4]):
        assert A.parse_state(bad) is None


@pytest.mark.asyncio
async def test_callback_exchanges_code_and_saves_refresh_token(tmp_path):
    f = fetch(Answer(TOKENS))
    a = make(tmp_path, f)
    url = a.start_login("http://mirror.local/cb")
    state = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["state"][0]
    assert await a.handle_callback("code1", state) is None
    form = f.call_args.kwargs["data"]
    assert f.call_args.args[0] == A.TOKEN_URL
    assert form == {"grant_type": "authorization_code", "client_id": "cid", "client_secret": "sec", "code": "code1",
                    "audience": A.AUDIENCE_EU, "redirect_uri": "https://example.org/cb"}
    assert saved(tmp_path)["refresh_token"] == "ref1" and "nonce" not in saved(tmp_path)
    assert stat.S_IMODE(os.stat(tmp_path / "token.json").st_mode) == 0o600
    assert await a.access_token() == ("acc1", None)


@pytest.mark.asyncio
async def test_bad_nonce_rejected_without_calling_tesla(tmp_path):
    f = fetch()
    a = make(tmp_path, f)
    a.start_login("http://mirror.local/cb")
    assert await a.handle_callback("code1", A.make_state("http://mirror.local/cb")) == A.LOGIN_NEEDED
    assert await a.handle_callback("code1", None) == A.LOGIN_NEEDED
    f.assert_not_called()


@pytest.mark.asyncio
async def test_refresh_rotates_and_saves_before_returning(tmp_path):
    clock = Clock()
    (tmp_path / "token.json").write_text(json.dumps({"refresh_token": "old"}))
    f = fetch(Answer({"access_token": "acc2", "refresh_token": "new", "expires_in": 600}))
    a = make(tmp_path, f, clock)
    assert await a.access_token() == ("acc2", None)
    assert f.call_args.kwargs["data"] == {"grant_type": "refresh_token", "client_id": "cid", "refresh_token": "old"}
    assert saved(tmp_path)["refresh_token"] == "new"
    assert make(tmp_path, fetch()).state["refresh_token"] == "new"  # a restart finds it


@pytest.mark.asyncio
async def test_cached_access_token_reused_until_expiry_minus_60s(tmp_path):
    clock = Clock()
    (tmp_path / "token.json").write_text(json.dumps({"refresh_token": "r"}))
    f = fetch(Answer({"access_token": "a", "refresh_token": "r2", "expires_in": 600}),
              Answer({"access_token": "b", "refresh_token": "r3", "expires_in": 600}))
    a = make(tmp_path, f, clock)
    await a.access_token()
    clock.advance(539)
    assert await a.access_token() == ("a", None) and f.await_count == 1
    clock.advance(1)
    assert await a.access_token() == ("b", None) and f.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["http 400", "rejected"])
async def test_login_required_clears_refresh_token(tmp_path, error):
    (tmp_path / "token.json").write_text(json.dumps({"refresh_token": "r"}))
    a = make(tmp_path, fetch(Answer(None, error)))
    assert await a.access_token() == (None, A.LOGIN_NEEDED)
    assert "refresh_token" not in saved(tmp_path) and not a.logged_in


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["offline", "http 503", "http 429"])
async def test_outage_keeps_the_login(tmp_path, error):
    (tmp_path / "token.json").write_text(json.dumps({"refresh_token": "r"}))
    a = make(tmp_path, fetch(Answer(None, error)))
    assert await a.access_token() == (None, A.UNAVAILABLE)
    assert saved(tmp_path)["refresh_token"] == "r"


@pytest.mark.asyncio
async def test_pasted_redirect_url_and_bare_code(tmp_path):
    f = fetch(Answer(TOKENS), Answer({**TOKENS, "refresh_token": "ref9"}))
    a = make(tmp_path, f)
    state = urllib.parse.parse_qs(urllib.parse.urlsplit(a.start_login("http://m/cb")).query)["state"][0]
    pasted = f"https://example.org/cb?code=abc&state={state}"
    assert await a.use_pasted(pasted) is None
    assert await a.use_pasted(pasted) is None and f.await_count == 1  # same code isn't sent twice
    assert await a.use_pasted("  newcode ") is None  # bare code, no state to check
    assert f.call_args.kwargs["data"]["code"] == "newcode" and saved(tmp_path)["refresh_token"] == "ref9"


@pytest.mark.asyncio
async def test_pasted_url_with_wrong_state_rejected(tmp_path):
    f = fetch()
    a = make(tmp_path, f)
    a.start_login("http://m/cb")
    assert await a.use_pasted(f"https://x/cb?code=abc&state={A.make_state('http://m/cb')}") == A.LOGIN_NEEDED
    f.assert_not_called()


@pytest.mark.asyncio
async def test_partner_token_request(tmp_path):
    f = fetch(Answer({"access_token": "partner"}))
    a = A.TeslaAuth(str(tmp_path), "cid", "sec", "https://x/cb", f, audience=A.AUDIENCE_NA)
    assert await a.partner_token() == ("partner", None)
    assert f.call_args.kwargs["data"] == {"grant_type": "client_credentials", "client_id": "cid",
                                          "client_secret": "sec", "scope": A.SCOPE, "audience": A.AUDIENCE_NA}


@pytest.mark.asyncio
async def test_a_pasted_code_is_tried_again_when_tesla_was_unreachable(tmp_path):
    from unittest.mock import AsyncMock

    from mirrordash_tesla.fleet.auth import UNAVAILABLE, TeslaAuth
    from tests.fleet_helpers import Answer, Clock
    fetch = AsyncMock(side_effect=[Answer(None, "offline"),
                                   Answer({"access_token": "a", "refresh_token": "r", "expires_in": 3600})])
    auth = TeslaAuth(str(tmp_path), "id", "secret", "https://example.github.io/callback", fetch, clock=Clock())
    assert await auth.use_pasted("code123") == UNAVAILABLE
    assert await auth.use_pasted("code123") is None and auth.logged_in


def test_a_broken_token_file_means_logged_out_and_saving_leaves_no_temp_file(tmp_path):
    (tmp_path / "token.json").write_text("{broken")
    a = make(tmp_path, fetch())
    assert not a.logged_in
    a.start_login("http://m/cb")
    assert "nonce" in saved(tmp_path) and not (tmp_path / "token.json.tmp").exists()
    assert stat.S_IMODE(os.stat(tmp_path / "token.json").st_mode) == 0o600
