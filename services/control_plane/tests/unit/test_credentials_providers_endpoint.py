"""The /v1/credentials/providers dropdown source: opencode-go catalog entries
must surface as the single storable provider id "opencode"."""
from __future__ import annotations

import types
from dataclasses import replace

import pytest

from control_plane.auth.principal import Principal
from control_plane.config import Settings
from control_plane.model_catalog import ModelEntry
from control_plane.routers.credentials import (
    _KNOWN_PROVIDERS,
    _PROVIDER_LABELS,
    list_api_key_providers,
)

pytestmark = pytest.mark.unit


def test_opencode_is_a_known_api_key_provider() -> None:
    assert "opencode" in _KNOWN_PROVIDERS
    assert _PROVIDER_LABELS["opencode"] == "OpenCode (Zen / Go)"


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


async def _list(catalog: list[ModelEntry], settings: Settings) -> dict:  # type: ignore[type-arg]
    state = types.SimpleNamespace(model_catalog=catalog, settings=settings)
    request = types.SimpleNamespace(app=types.SimpleNamespace(state=state))
    principal = Principal(tenant_id="t1", role="admin", is_staff=False, user_id="u1")
    return await list_api_key_providers(request, p=principal)  # type: ignore[arg-type]


@pytest.mark.parametrize("changes,expected", [
    ({}, ["anthropic", "openai"]),
    ({"antigravity_oauth_client_secret": "s"}, ["anthropic", "openai", "antigravity"]),
    ({"antigravity_oauth_client_secret": "s", "oauth_subscription_kill_switch": True}, []),
])
async def test_subscriptions_that_can_be_connected(changes, expected) -> None:
    result = await _list([], replace(SETTINGS, **changes))
    assert result["subscriptions"] == expected


async def test_providers_endpoint_dedupes_opencode_go() -> None:
    # Catalog containing both opencode-go (Go) and opencode (paid Zen)
    # api_key entries, plus a free entry that must not appear at all.
    catalog = [
        ModelEntry(
            id="opencode-go/glm-5.2", provider="opencode-go", label="glm-5.2",
            category="api_key", credentials=("opencode_api_key",), drivers=("opencode",),
        ),
        ModelEntry(
            id="opencode/kimi-k2", provider="opencode", label="kimi-k2",
            category="api_key", credentials=("opencode_api_key",), drivers=("opencode",),
        ),
        ModelEntry(
            id="opencode/deepseek-v4-flash-free", provider="opencode",
            label="deepseek-v4-flash-free", category="free",
            credentials=("keyless",), drivers=("opencode",),
        ),
    ]
    result = await _list(catalog, SETTINGS)

    assert result["providers"] == [{"id": "opencode", "label": "OpenCode (Zen / Go)"}]
