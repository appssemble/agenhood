from __future__ import annotations

import pytest

from agentcore.models import AgentConfig
from control_plane.config_validation import validate_config
from control_plane.credentials_service import credential_provider_for, provider_for_model
from control_plane.errors import APIError
from control_plane.model_catalog import (
    ModelEntry,
    annotate,
    antigravity_entries,
    is_valid,
    load_catalog,
    methods_from_credential_rows,
)

pytestmark = pytest.mark.unit

LIMITS = {"allowed_drivers": ["antigravity", "claude-code"]}


def _catalog() -> list[ModelEntry]:
    return [
        ModelEntry(**{**e, "credentials": tuple(e["credentials"]), "drivers": tuple(e["drivers"])})
        for e in antigravity_entries([("claude-opus-5-5-high", "Claude Opus 5.5 (High)")])
    ]


def test_claude_slug_resolves_to_the_antigravity_credential() -> None:
    assert _catalog()[0].id == "antigravity/claude-opus-5-5-high"
    assert credential_provider_for(provider_for_model(_catalog()[0].id)) == "antigravity"


@pytest.mark.parametrize("status,available", [("active", True), ("reauth_required", False)])
def test_available_only_with_an_active_subscription(status: str, available: bool) -> None:
    methods = methods_from_credential_rows(
        [{"provider": "antigravity", "auth_method": "oauth_subscription", "status": status}]
    )
    entry = annotate(_catalog(), "antigravity", methods)[0]
    assert entry["available"] is available
    assert entry["requires"] == ([] if available else ["antigravity_subscription"])


def test_anthropic_subscription_does_not_unlock_antigravity() -> None:
    methods = methods_from_credential_rows(
        [{"provider": "anthropic", "auth_method": "oauth_subscription", "status": "active"}]
    )
    assert methods == {"keyless", "anthropic_subscription"}
    assert annotate(_catalog(), "antigravity", methods)[0]["available"] is False


def test_committed_catalog_offers_antigravity_models_to_that_driver_only() -> None:
    catalog = load_catalog()
    entries = [e for e in catalog if e.provider == "antigravity"]
    assert entries
    assert all(e.id.startswith("antigravity/") and e.drivers == ("antigravity",) for e in entries)
    assert not is_valid(catalog, entries[0].id, "claude-code")


@pytest.mark.parametrize("mode,ok", [("augment", True), ("replace", False)])
def test_system_prompt_cannot_be_replaced(mode: str, ok: bool) -> None:
    model = next(e.id for e in load_catalog() if e.provider == "antigravity")
    config = AgentConfig(driver="antigravity", model=model, system_prompt_mode=mode)
    if ok:
        validate_config(config, LIMITS)
        return
    with pytest.raises(APIError) as exc:
        validate_config(config, LIMITS)
    assert exc.value.field == "system_prompt_mode"
