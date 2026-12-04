"""AgentConfig.speed: off by default, only the known tiers."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from agentcore.models import AgentConfig


def test_speed_defaults_to_standard():
    assert AgentConfig(driver="codex", model="gpt-6.2-sol").speed is None


@pytest.mark.parametrize("speed", ["fast", "ultrafast"])
def test_speed_accepts_known_tiers(speed):
    assert AgentConfig(driver="codex", model="gpt-6.2-sol", speed=speed).speed == speed


def test_speed_rejects_unknown_tier():
    with pytest.raises(ValidationError):
        AgentConfig(driver="codex", model="gpt-6.2-sol", speed="priority")
