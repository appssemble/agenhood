"""Unit tests for the submit-path credential resolution (opencode Go/Zen rules).

Uses a fake AsyncSession that returns canned credential rows and a monkeypatched
master key — no DB, no docker.
"""
from __future__ import annotations

import os
from datetime import timedelta
from typing import Any

import pytest

import control_plane.routers.tasks as tasks_mod
from control_plane.config import Settings
from control_plane.credentials_service import build_credential_row
from control_plane.errors import APIError
from control_plane.routers.tasks import resolve_task_credential
from control_plane.schemas import AgentConfig

pytestmark = pytest.mark.unit

MASTER = os.urandom(32)
SETTINGS = Settings(
    database_url="postgresql+asyncpg://x:x@localhost/x",
    seed_tenant_id="ten_seed",
    seed_api_key="tk_live_seed",
    seed_llm_api_key="",
    agent_image_tag="test",
    internal_network="test",
    readyz_timeout_seconds=1.0,
    shim_port=8080,
)


class FakeResult:
    def __init__(self, rows: list[dict]):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows


class FakeSession:
    """Records the provider each credential query filtered on."""

    def __init__(self, rows_by_provider: dict[str, list[dict]]):
        self.rows_by_provider = rows_by_provider
        self.queried_providers: list[str] = []

    async def execute(self, stmt: Any) -> FakeResult:
        # The credential select filters on tenant_id and provider; pull the
        # provider literal out of the compiled statement's params.
        params = stmt.compile().params
        provider = next(
            v for k, v in params.items() if k.startswith("provider")
        )
        self.queried_providers.append(provider)
        return FakeResult(self.rows_by_provider.get(provider, []))


def _config(model: str) -> AgentConfig:
    return AgentConfig(driver="opencode", model=model, tools=[])


def _key_row(provider: str, api_key: str) -> dict:
    return build_credential_row(
        tenant_id="ten_1", provider=provider, api_key=api_key,
        created_by=None, master_key=MASTER,
    )


@pytest.fixture(autouse=True)
def _master_key(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tasks_mod, "load_key_from_env", lambda: MASTER)


async def test_free_zen_without_key_is_keyless() -> None:
    session = FakeSession({})
    cred, kind, meta, used = await resolve_task_credential(
        session, settings=SETTINGS, tenant_id="ten_1",
        config=_config("opencode/deepseek-v4-flash-free"), timeout_seconds=600,
    )
    assert (cred, kind, meta, used) == ("", "api_key", {}, "keyless")


async def test_free_zen_with_stored_key_injects_it() -> None:
    # A stored opencode key is injected even for free models (lifts rate limits).
    session = FakeSession({"opencode": [_key_row("opencode", "oc-live-1234")]})
    cred, kind, _meta, used = await resolve_task_credential(
        session, settings=SETTINGS, tenant_id="ten_1",
        config=_config("opencode/deepseek-v4-flash-free"), timeout_seconds=600,
    )
    assert cred == "oc-live-1234"
    assert kind == "api_key"
    assert used == "api_key"


async def test_go_model_without_key_rejected() -> None:
    session = FakeSession({})
    with pytest.raises(APIError) as exc:
        await resolve_task_credential(
            session, settings=SETTINGS, tenant_id="ten_1",
            config=_config("opencode-go/glm-5.2"), timeout_seconds=600,
        )
    assert exc.value.code == "no_credential"


async def test_go_model_uses_the_opencode_credential_row() -> None:
    # opencode-go models look up the row stored under provider "opencode".
    session = FakeSession({"opencode": [_key_row("opencode", "oc-live-1234")]})
    cred, kind, _meta, used = await resolve_task_credential(
        session, settings=SETTINGS, tenant_id="ten_1",
        config=_config("opencode-go/glm-5.2"), timeout_seconds=600,
    )
    assert cred == "oc-live-1234"
    assert kind == "api_key"
    assert used == "api_key"
    assert session.queried_providers == ["opencode"]


async def test_paid_zen_without_key_rejected() -> None:
    session = FakeSession({})
    with pytest.raises(APIError) as exc:
        await resolve_task_credential(
            session, settings=SETTINGS, tenant_id="ten_1",
            config=_config("opencode/kimi-k2"), timeout_seconds=600,
        )
    assert exc.value.code == "no_credential"


async def test_anthropic_behavior_unchanged() -> None:
    session = FakeSession({"anthropic": [_key_row("anthropic", "sk-ant-9999")]})
    cred, kind, _meta, used = await resolve_task_credential(
        session, settings=SETTINGS, tenant_id="ten_1",
        config=AgentConfig(driver="vanilla", model="claude-opus-4-7", tools=["bash"]),
        timeout_seconds=600,
    )
    assert cred == "sk-ant-9999"
    assert used == "api_key"


# --- antigravity: hour-long tokens ------------------------------------------


def _fresh_token(monkeypatch: pytest.MonkeyPatch, *, seconds: int) -> list[timedelta]:
    """Fake the refresh with a token of this lifetime; returns the lifetimes asked for."""
    asked: list[timedelta] = []

    async def fake(session, row, *, settings, master_key, now, min_lifetime):
        asked.append(min_lifetime)
        return {"access_token": "acc", "refresh_token": "ref", "account_id": "acct",
                "id_token": None, "expires_at": now + timedelta(seconds=seconds)}

    monkeypatch.setattr("control_plane.oauth_service.ensure_fresh_oauth", fake)
    return asked


def _oauth_session(provider: str) -> FakeSession:
    session = FakeSession({provider: [
        {"id": "cred_1", "provider": provider, "auth_method": "oauth_subscription",
         "status": "active"},
    ]})

    async def commit() -> None:
        pass

    session.commit = commit  # type: ignore[attr-defined]
    return session


async def _resolve(provider: str, driver: str, model: str, timeout_seconds: int):
    return await resolve_task_credential(
        _oauth_session(provider), settings=SETTINGS, tenant_id="ten_1",
        config=AgentConfig(driver=driver, model=model), timeout_seconds=timeout_seconds,
    )


async def test_antigravity_asks_for_a_token_that_outlasts_the_task(monkeypatch) -> None:
    asked = _fresh_token(monkeypatch, seconds=3599)
    cred, kind, meta, _used = await _resolve(
        "antigravity", "antigravity", "antigravity/gemini-4-neon-low", 1800
    )
    assert (cred, kind) == ("acc", "oauth_subscription")
    assert asked == [timedelta(seconds=2100)]
    assert list(meta) == ["expires_ms"]


async def test_antigravity_task_longer_than_a_token_is_rejected(monkeypatch) -> None:
    _fresh_token(monkeypatch, seconds=3599)
    with pytest.raises(APIError) as exc:
        await _resolve("antigravity", "antigravity", "antigravity/gemini-4-neon-low", 3400)
    assert exc.value.code == "task_timeout_too_long"
    assert "3299 seconds" in exc.value.message


async def test_other_subscriptions_keep_their_metadata(monkeypatch) -> None:
    asked = _fresh_token(monkeypatch, seconds=7200)
    _cred, _kind, meta, _used = await _resolve("openai", "codex", "gpt-6.2-sol", 1800)
    assert asked == [timedelta(0)]
    assert meta["refresh_token"] == "ref" and meta["account_id"] == "acct"


# --- order of preference -----------------------------------------------------


def _sub_row(cid: str) -> dict:
    return {"id": cid, "provider": "anthropic", "auth_method": "oauth_subscription",
            "status": "active"}


async def _resolve_ordered(monkeypatch, rows: list[dict], *, reauth=(), short=()):
    from control_plane.oauth_service import OAuthReauthRequired

    async def fake(session, row, *, settings, master_key, now, min_lifetime):
        if row["id"] in reauth:
            raise OAuthReauthRequired()
        lifetime = 60 if row["id"] in short else 7200
        return {"access_token": row["id"], "refresh_token": "r", "account_id": "a",
                "id_token": None, "expires_at": now + timedelta(seconds=lifetime)}

    monkeypatch.setattr("control_plane.oauth_service.ensure_fresh_oauth", fake)
    session = _oauth_session("anthropic")
    session.rows_by_provider = {"anthropic": rows}
    credential, kind, _meta, used = await resolve_task_credential(
        session, settings=SETTINGS, tenant_id="ten_1",
        config=AgentConfig(driver="claude-code", model="sonnet"), timeout_seconds=600,
    )
    assert kind == used
    return credential


async def test_first_credential_in_the_list_wins(monkeypatch) -> None:
    key = _key_row("anthropic", "sk-ant-1")
    assert await _resolve_ordered(monkeypatch, [key, _sub_row("s1")]) == "sk-ant-1"
    assert await _resolve_ordered(monkeypatch, [_sub_row("s2"), _sub_row("s1"), key]) == "s2"


async def test_moves_down_the_list_when_one_cannot_be_used(monkeypatch) -> None:
    rows = [_sub_row("s1"), _sub_row("s2"), _key_row("anthropic", "sk-ant-1")]
    assert await _resolve_ordered(monkeypatch, rows, reauth=["s1"]) == "s2"
    assert await _resolve_ordered(monkeypatch, rows, short=["s1"]) == "s2"
    assert await _resolve_ordered(monkeypatch, rows, reauth=["s1"], short=["s2"]) == "sk-ant-1"


async def test_no_usable_credential_in_the_list_is_rejected(monkeypatch) -> None:
    with pytest.raises(APIError) as exc:
        await _resolve_ordered(monkeypatch, [_sub_row("s1"), _sub_row("s2")],
                               reauth=["s1", "s2"])
    assert exc.value.code == "no_credential"
