from __future__ import annotations

import dataclasses
import os
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx
from httpx import ASGITransport, AsyncClient

from control_plane.config import Settings

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (bool(os.environ.get("DOCKER_HOST")) or os.path.exists("/var/run/docker.sock")),
        reason="needs docker for testcontainers postgres",
    ),
]

_ADMIN_AUTH = {"Authorization": "Bearer boot-test-key"}
_BASE = "/v1/credentials/oauth/antigravity"
_TOKENS = {"access_token": "ya29.acc", "refresh_token": "1//ref", "expires_in": 3599}


@pytest.fixture
def app(app_with_admin_key: Any) -> Iterator[Any]:
    original = app_with_admin_key.state.settings
    app_with_admin_key.state.settings = dataclasses.replace(
        original, antigravity_oauth_client_secret="test-secret"
    )
    yield app_with_admin_key
    app_with_admin_key.state.settings = original


async def _login(client: AsyncClient, suffix: str) -> None:
    r = await client.post(
        "/admin/v1/tenants", headers=_ADMIN_AUTH,
        json={"name": f"Acme-{suffix}", "limits": {},
              "owner": {"email": f"o-{suffix}@acme.example.com", "name": "O", "password": "pw"}},
    )
    assert r.status_code == 201, r.text
    lr = await client.post("/v1/auth/login",
                           json={"email": f"o-{suffix}@acme.example.com", "password": "pw"})
    assert lr.status_code == 200, lr.text


def _client(app: Any) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="https://test")


async def _start(client: AsyncClient) -> tuple[str, str]:
    r = await client.post(f"{_BASE}/start", json={"tos_acknowledged": True})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["authorize_url"].startswith("https://accounts.google.com/o/oauth2/auth?")
    return body["connection_id"], parse_qs(urlparse(body["authorize_url"]).query)["state"][0]


def _mock_token(status: int, body: dict[str, object]) -> respx.Route:
    return respx.post(Settings.from_env().antigravity_oauth_token_url).mock(
        return_value=httpx.Response(status, json=body)
    )


@respx.mock
async def test_complete_accepts_the_callback_url_and_stores_the_credential(app: Any) -> None:
    route = _mock_token(200, _TOKENS)
    async with _client(app) as client:
        await _login(client, "agok")
        cid, state = await _start(client)
        r = await client.post(f"{_BASE}/complete", json={
            "connection_id": cid,
            "code": f"https://antigravity.google/oauth-callback?state={state}&code=4%2F0Abc",
        })
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "connected"
        assert parse_qs(route.calls.last.request.content.decode())["code"] == ["4/0Abc"]
        listing = await client.get("/v1/credentials")
        cred = next(c for c in listing.json()["credentials"] if c["provider"] == "antigravity")
        assert cred["auth_method"] == "oauth_subscription" and cred["status"] == "active"
        assert "ya29.acc" not in listing.text and "1//ref" not in listing.text


@respx.mock
async def test_failed_exchange_marks_the_connection_failed(app: Any) -> None:
    _mock_token(400, {"error": "invalid_grant"})
    async with _client(app) as client:
        await _login(client, "agfail")
        cid, _ = await _start(client)
        r = await client.post(f"{_BASE}/complete", json={"connection_id": cid, "code": "bad"})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "failed" and r.json()["error"] == "invalid_grant"


async def test_state_mismatch_is_rejected(app: Any) -> None:
    async with _client(app) as client:
        await _login(client, "agstate")
        cid, _ = await _start(client)
        r = await client.post(f"{_BASE}/complete",
                              json={"connection_id": cid, "code": "4/0Abc#wrong"})
        assert r.status_code == 400 and "state_mismatch" in r.text


async def test_anthropic_route_cannot_finish_an_antigravity_connection(app: Any) -> None:
    async with _client(app) as client:
        await _login(client, "agcross")
        cid, _ = await _start(client)
        r = await client.post("/v1/credentials/oauth/anthropic/complete",
                              json={"connection_id": cid, "code": "x"})
        assert r.status_code == 400 and "wrong_provider" in r.text


async def test_start_needs_the_terms_acknowledged(app: Any) -> None:
    async with _client(app) as client:
        await _login(client, "agtos")
        r = await client.post(f"{_BASE}/start", json={})
        assert r.status_code == 400 and "tos_required" in r.text


async def test_kill_switch_blocks_start_and_hides_subscriptions(app: Any) -> None:
    async with _client(app) as client:
        await _login(client, "agkill")
        app.state.settings = dataclasses.replace(
            app.state.settings, oauth_subscription_kill_switch=True
        )
        r = await client.post(f"{_BASE}/start", json={"tos_acknowledged": True})
        assert r.status_code == 400 and "oauth_disabled" in r.text
        providers = await client.get("/v1/credentials/providers")
        assert providers.json()["subscriptions"] == []


async def test_without_a_client_secret_the_provider_is_off(app: Any) -> None:
    async with _client(app) as client:
        await _login(client, "agoff")
        listed = (await client.get("/v1/credentials/providers")).json()["subscriptions"]
        assert listed == ["anthropic", "openai", "antigravity"]
        app.state.settings = dataclasses.replace(
            app.state.settings, antigravity_oauth_client_secret=""
        )
        listed = (await client.get("/v1/credentials/providers")).json()["subscriptions"]
        assert listed == ["anthropic", "openai"]
        for path, body in (("start", {"tos_acknowledged": True}),
                           ("complete", {"connection_id": "oac_x", "code": "x"})):
            r = await client.post(f"{_BASE}/{path}", json=body)
            assert r.status_code == 400 and "oauth_not_configured" in r.text
