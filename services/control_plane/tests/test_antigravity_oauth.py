from __future__ import annotations

import base64
import dataclasses
import json
import logging
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx

from control_plane.antigravity_oauth import (
    build_authorize_url,
    exchange_code,
    refresh_access_token,
    split_pasted_code,
)
from control_plane.config import Settings
from control_plane.openai_oauth import DeviceFlowError

pytestmark = pytest.mark.unit

_SECRET = "test-client-secret"


def _s(secret: str = _SECRET) -> Settings:
    return dataclasses.replace(Settings.from_env(), antigravity_oauth_client_secret=secret)


def _id_token(claims: dict[str, str]) -> str:
    seg = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"h.{seg}.s"


def _mock(status: int, body: dict[str, object]) -> respx.Route:
    return respx.post(_s().antigravity_oauth_token_url).mock(
        return_value=httpx.Response(status, json=body)
    )


def _form(route: respx.Route) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(route.calls.last.request.content.decode()).items()}


def test_secret_defaults_to_empty_and_reads_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTIGRAVITY_OAUTH_CLIENT_SECRET", raising=False)
    assert Settings.from_env().antigravity_oauth_client_secret == ""
    monkeypatch.setenv("ANTIGRAVITY_OAUTH_CLIENT_SECRET", "s3")
    assert Settings.from_env().antigravity_oauth_client_secret == "s3"


def test_empty_override_keeps_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTIGRAVITY_OAUTH_TOKEN_URL", "")
    assert Settings.from_env().antigravity_oauth_token_url == "https://oauth2.googleapis.com/token"
    monkeypatch.setenv("ANTIGRAVITY_OAUTH_TOKEN_URL", "https://proxy.test/token")
    assert Settings.from_env().antigravity_oauth_token_url == "https://proxy.test/token"


def test_authorize_url_asks_for_an_offline_token() -> None:
    url = build_authorize_url(_s(), state="st8", code_challenge="chal")
    q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    assert url.startswith("https://accounts.google.com/o/oauth2/auth?")
    assert q["access_type"] == "offline" and q["prompt"] == "consent"
    assert q["state"] == "st8"
    assert q["code_challenge"] == "chal" and q["code_challenge_method"] == "S256"
    assert "https://www.googleapis.com/auth/cloud-platform" in q["scope"].split()
    assert _SECRET not in url


@pytest.mark.parametrize("raw,expected", [
    ("4/0Abc-d_e", ("4/0Abc-d_e", "")),
    ("  4/0Abc#st8 ", ("4/0Abc", "st8")),
    ("https://antigravity.google/oauth-callback?state=st8&code=4%2F0Abc&scope=x",
     ("4/0Abc", "st8")),
    ("https://antigravity.google/oauth-callback?error=access_denied", ("", "")),
])
def test_split_pasted_code(raw: str, expected: tuple[str, str]) -> None:
    assert split_pasted_code(raw) == expected


@respx.mock
async def test_exchange_sends_secret_and_returns_tokens() -> None:
    route = _mock(200, {"access_token": "acc", "refresh_token": "ref", "expires_in": 3599,
                        "id_token": _id_token({"sub": "10987"})})
    out = await exchange_code(_s(), code="c", code_verifier="v")
    form = _form(route)
    assert form["grant_type"] == "authorization_code"
    assert form["client_secret"] == _SECRET and form["code_verifier"] == "v"
    assert out == {"access_token": "acc", "refresh_token": "ref", "id_token": "",
                   "account_id": "10987", "account_key": "10987",
                   "expires_in": 3599}


@respx.mock
@pytest.mark.parametrize("body", [
    {"access_token": "acc", "expires_in": 3599},
    {"refresh_token": "ref", "expires_in": 3599},
])
async def test_exchange_needs_both_tokens(body: dict[str, object]) -> None:
    _mock(200, body)
    with pytest.raises(DeviceFlowError, match="malformed_token_response"):
        await exchange_code(_s(), code="c", code_verifier="v")


@respx.mock
async def test_refresh_keeps_the_stored_refresh_token() -> None:
    route = _mock(200, {"access_token": "new", "expires_in": 3599})
    out = await refresh_access_token(_s(), "old-ref")
    assert _form(route)["refresh_token"] == "old-ref"
    assert out["access_token"] == "new" and out["refresh_token"] == "old-ref"


@respx.mock
async def test_refresh_4xx_is_permanent() -> None:
    _mock(400, {"error": "invalid_grant"})
    with pytest.raises(DeviceFlowError, match="invalid_grant"):
        await refresh_access_token(_s(), "old-ref")


@respx.mock
async def test_refresh_5xx_is_retryable() -> None:
    _mock(503, {})
    with pytest.raises(httpx.HTTPStatusError):
        await refresh_access_token(_s(), "old-ref")


@respx.mock
async def test_missing_secret_never_calls_google() -> None:
    route = _mock(200, {})
    with pytest.raises(DeviceFlowError, match="oauth_not_configured"):
        await refresh_access_token(_s(""), "old-ref")
    assert not route.called


@respx.mock
async def test_failures_log_only_the_error_code(caplog: pytest.LogCaptureFixture) -> None:
    _mock(400, {"error": "invalid_grant", "error_description": "echo old-ref"})
    with caplog.at_level(logging.DEBUG), pytest.raises(DeviceFlowError):
        await refresh_access_token(_s(), "old-ref")
    assert "invalid_grant" in caplog.text
    assert "old-ref" not in caplog.text and _SECRET not in caplog.text
