"""speed: container setting for codex and claude-code, limited to the tiers the
model offers in the catalog."""
from __future__ import annotations

import pytest

from agentcore.models import AgentConfig
from control_plane.config_validation import SPEED_DRIVERS, validate_config
from control_plane.errors import APIError
from control_plane.schemas import ConfigPatch

pytestmark = pytest.mark.unit

LIMITS = {"allowed_drivers": ["vanilla", "opencode", "claude-code", "codex", "api"]}


def test_speed_drivers():
    assert SPEED_DRIVERS == {"codex", "claude-code"}


@pytest.mark.parametrize(("driver", "model", "speed"), [
    ("codex", "gpt-6.1-sol", "fast"),
    ("codex", "gpt-6.2-sol", "ultrafast"),
    ("claude-code", "opus", "fast"),
    ("claude-code", "fable", "fast"),
])
def test_speed_accepted_where_the_model_offers_it(driver, model, speed):
    validate_config(AgentConfig(driver=driver, model=model, speed=speed), LIMITS)


@pytest.mark.parametrize(("driver", "model", "speed"), [
    ("codex", "gpt-6.1-sol", "ultrafast"),
    ("claude-code", "sonnet", "fast"),
    ("claude-code", "opus", "ultrafast"),
])
def test_speed_rejected_where_the_model_lacks_it(driver, model, speed):
    with pytest.raises(APIError) as exc:
        validate_config(AgentConfig(driver=driver, model=model, speed=speed), LIMITS)
    assert exc.value.field == "speed"


def test_speed_rejected_for_other_drivers():
    with pytest.raises(APIError) as exc:
        validate_config(AgentConfig(driver="opencode", model="gpt-6.1-sol", speed="fast"), LIMITS)
    assert exc.value.field == "speed"


def test_patch_speed_flows_into_agent_config():
    assert ConfigPatch(driver="codex", model="gpt-6.2-sol").to_agent_config().speed is None
    patch = ConfigPatch(driver="codex", model="gpt-6.2-sol", speed="ultrafast")
    assert patch.to_agent_config().speed == "ultrafast"
